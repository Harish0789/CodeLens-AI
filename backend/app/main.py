"""CodeLens AI - HTTP API.

    uvicorn app.main:app --port 8000        (run from the backend folder)

Endpoints
    GET  /api/health          brains + languages available on this machine
    GET  /api/examples        sample programs for the editor
    POST /api/analyze         static analysis (tokens, AST, issues, complexity, flowchart)
    POST /api/run             execute + trace (Python) or compile + run (other languages)
    POST /api/sheet           study sheet: trace table + variables + notes for one run
    POST /api/agent/run       run the agent; Server-Sent Events stream of its steps
    POST /api/feedback        learner rating of an agent answer
    POST /api/quiz/generate   tracing quiz built from the program's real execution
    POST /api/quiz/submit     grade a quiz
    GET  /api/metrics         evaluation dashboard numbers
"""
from __future__ import annotations

import json

from fastapi import FastAPI, HTTPException, Request
from starlette.middleware.trustedhost import TrustedHostMiddleware
from starlette.responses import JSONResponse
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from . import config
from .agents import concepts, learning
from .agents.runner import run_agent
from .agents.personal import Provider
from .agents.sheet import build_sheet
from .agents.sheet_generic import build_generic_sheet
from .analyzer.static import analyze
from .data.samples import example_menu
from .evaluation import quiz, store
from .execution import runners
from .execution.trace import trace_any, trace_program

VERSION = "2.2.0"
API_LEVEL = 8
MAX_CODE = 20000

app = FastAPI(title="CodeLens AI", version=VERSION)
DEV_ORIGINS = ("http://localhost:5173", "http://127.0.0.1:5173")
app.add_middleware(
    CORSMiddleware,
    allow_origins=list(DEV_ORIGINS),
    allow_methods=["*"], allow_headers=["*"],
)


@app.middleware("http")
async def local_browser_only(request: Request, call_next):
    """Reject unrelated browser origins before they can start a run."""
    origin = request.headers.get("origin")
    if origin is not None and origin not in (*DEV_ORIGINS, f"http://{request.headers['host']}"):
        return JSONResponse({"detail": "Open CodeLens from its local address."}, status_code=403)
    response = await call_next(request)
    if request.url.path in ("/", "/index.html"):
        response.headers["Cache-Control"] = "no-cache"
    return response


app.add_middleware(TrustedHostMiddleware, allowed_hosts=["localhost", "127.0.0.1"])


class CodeRequest(BaseModel):
    code: str = Field(max_length=MAX_CODE)
    language: str = "python"
    stdin: str = Field(default="", max_length=10000)
    interactive: bool = False     # stop with status "needs_input" instead of failing when input runs out
    seed: int | None = None       # fixes `random` for the repeated runs of one interactive session
    filename: str = Field(default="", max_length=80)       # the name the learner gave the file being run
    files: dict[str, str] = Field(default_factory=dict)    # the other files of the project: name -> text


class SheetRequest(CodeRequest):
    rows: str = Field(default="auto", max_length=20)


class AgentRequest(CodeRequest):
    goal: str = "auto"
    question: str = Field(default="", max_length=2000)
    expected_output: str | None = Field(default=None, max_length=10000)
    brain: str = "auto"
    provider_url: str = Field(default="", max_length=500)
    provider_model: str = Field(default="", max_length=150)


class FeedbackRequest(BaseModel):
    run_id: str
    rating: int = Field(ge=1, le=5)


class QuizSubmission(BaseModel):
    quiz_id: str
    answers: dict[str, int]
    duration_ms: float = Field(ge=0)


def _language(name: str) -> str:
    if name not in runners.LANGUAGES:
        raise HTTPException(status_code=400, detail=f"Unsupported language: {name}")
    return name


@app.get("/api/health")
def health() -> dict:
    # `api` goes up whenever the interface starts to need something new from the engine, so a window
    # that is still running an older engine can say so instead of half-working
    return {"status": "ok", "version": VERSION, "api": API_LEVEL, "brains": config.brains(),
            "default_brain": config.resolve_brain("auto"),
            "languages": runners.available_languages()}


@app.get("/api/examples")
def examples() -> list[dict]:
    return example_menu()


@app.post("/api/analyze")
def analyze_code(req: CodeRequest) -> dict:
    if _language(req.language) != "python":
        lines = req.code.splitlines()
        return {"ok": True, "language": req.language, "limited": True, "issues": [],
                "metrics": {"lines": len(lines),
                            "code_lines": sum(1 for ln in lines if ln.strip()),
                            "comment_lines": 0, "blank_lines": sum(1 for ln in lines if not ln.strip())},
                "note": "Deep static analysis (AST, issues, complexity, flowchart) is available for Python."}
    return analyze(req.code)


@app.post("/api/run")
def run_code(req: CodeRequest) -> dict:
    language = _language(req.language)
    # every language that can be stepped through on this computer gets a full trace
    trace = trace_any(language, req.code, req.stdin, interactive=req.interactive, seed=req.seed,
                      files=req.files, filename=req.filename or None)
    if trace is not None:
        if trace["status"] != "needs_input":  # a run that is still asking for input is not finished
            store.record_program_run(language=language, status=trace["status"],
                                     error_type=(trace["error"] or {}).get("type"),
                                     steps=len(trace["steps"]))
        # classes of this program that the agent has been taught to recognise, and how to draw them
        learned = learning.class_views(req.code, trace.get("final_vars") or {}, trace.get("steps")) \
            if language == "python" else {}
        return {**trace, "language": language, "traced": True, "learned": learned}
    result = runners.run(language, req.code, req.stdin, req.files, req.filename or None)
    store.record_program_run(language=language, status=result["status"],
                             error_type=(result["error"] or {}).get("type"), steps=0)
    error = result["error"]
    if error:
        error = {"line": None, "traceback": [], "friendly": error["message"], **error}
    return {"status": result["status"], "stdout": result["stdout"], "stderr": result["stderr"],
            "diagnostics": result["diagnostics"], "error": error, "steps": [], "truncated": False,
            "final_vars": {}, "inputs_used": [], "language": language, "traced": False,
            "waiting": None, "input_spans": [],
            "stats": {"steps": 0, "events": 0, "max_depth": 0, "duration_ms": 0, "line_counts": {}}}


@app.post("/api/agent/run")
def agent_run(req: AgentRequest, request: Request) -> StreamingResponse:
    language = _language(req.language)
    provider = None
    if req.brain == "personal":
        try:
            provider = Provider(req.provider_url, req.provider_model, request.headers.get("x-codelens-key", ""))
        except ValueError:
            raise HTTPException(400, "Check the HTTPS base URL, model ID and API key.") from None

    def stream():
        for event in run_agent(code=req.code, stdin=req.stdin, language=language, goal=req.goal,
                               question=req.question, expected_output=req.expected_output,
                               brain=req.brain, seed=req.seed, files=req.files, provider=provider):
            yield "data: " + json.dumps(event, ensure_ascii=False, default=str) + "\n\n"

    return StreamingResponse(stream(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


@app.post("/api/feedback")
def feedback(req: FeedbackRequest) -> dict:
    if not store.record_rating(req.run_id, req.rating):
        raise HTTPException(status_code=404, detail="Unknown agent run")
    return {"ok": True}


@app.post("/api/quiz/generate")
def quiz_generate(req: CodeRequest) -> dict:
    if _language(req.language) != "python":
        return {"quiz_id": None, "questions": [],
                "reason": "The tracing quiz needs line-level traces, which are available for Python."}
    return quiz.generate(req.code, req.stdin, req.seed, req.files)


@app.post("/api/sheet")
def sheet(req: SheetRequest) -> dict:
    language = _language(req.language)
    if language != "python":
        return build_generic_sheet(req.code, language, req.stdin, req.rows, req.files, req.filename or None)
    return build_sheet(req.code, req.stdin, req.seed, req.rows, req.files)


class LearnRequest(CodeRequest):
    variable: str | None = None


class SaveRequest(BaseModel):
    id: str


@app.post("/api/learn/propose")
def learn_propose(req: LearnRequest) -> dict:
    """Ask the configured language model what an unrecognised structure is; the trace checks the answer."""
    if _language(req.language) != "python":
        return {"ok": False, "message": "Learning new structures needs a traced run, which is available for Python."}
    trace = trace_program(req.code, req.stdin, seed=req.seed, files=req.files)
    if not trace["steps"]:
        return {"ok": False, "message": "The program did not run, so there is nothing to learn from."}
    try:
        return learning.propose(req.code, trace, req.variable)
    except learning.TeacherError as exc:
        return {"ok": False, "message": str(exc)}
    except SyntaxError:
        return {"ok": False, "message": "The program has a syntax error."}


@app.post("/api/learn/save")
def learn_save(req: SaveRequest) -> dict:
    return learning.save(req.id)


@app.get("/api/knowledge")
def knowledge() -> dict:
    """What the agent can recognise: its built-in cards and the ones it has learned."""
    asked = learning.teacher()
    return {"built_in": sorted({card.name for card in concepts.CARDS.values()}),
            "learned": learning.cards(), "teacher": asked[1] if asked else None}


@app.delete("/api/knowledge/{card_id}")
def knowledge_forget(card_id: str) -> dict:
    return {"ok": learning.forget(card_id)}


@app.post("/api/quiz/submit")
def quiz_submit(req: QuizSubmission) -> dict:
    result = quiz.grade(req.quiz_id, req.answers, req.duration_ms)
    if result is None:
        raise HTTPException(status_code=404, detail="This quiz has expired - generate a new one.")
    return result


@app.get("/api/metrics")
def metrics() -> dict:
    return store.metrics()


# Serve the built interface (frontend/dist) so one process is enough for a demo.
_dist = config.PROJECT_DIR / "frontend" / "dist"
if _dist.is_dir():
    app.mount("/", StaticFiles(directory=_dist, html=True), name="frontend")
