/*
 * CodeLens AI - execution tracer for Java programs.
 *
 * A stand-alone JDI (Java Debug Interface) program, started by java_trace.py:
 *
 *     java JavaTracer <source> <stdin> <result.json> <workdir> <max_events> <deadline> <interactive> <echo> [<file name>]
 *
 * It compiles the learner's program, runs it in a second JVM under the debugger and writes the
 * same result structure as tracer_runtime.py does for Python (status, events, final, stdout ...),
 * so that trace.build_trace() can turn it into steps.  Only the JDK is needed.
 *
 * How the program is followed
 *   - every line of every method of the learner's classes gets a breakpoint (one per entry of the
 *     line table, plus the places where a jump from another line lands), so a stop means "this
 *     line is about to execute" - like sys.settrace's "line".  Breakpoints, not single-stepping:
 *     the JDK's own code runs at full speed in between;
 *   - a stop in a frame that was not there before is a "call";
 *   - every return instruction gets a breakpoint as well.  A void return is reported directly;
 *     for a value, method-exit events are switched on just for that one instruction, because
 *     MethodExitEvent is the only way to see the returned value and leaving it on would slow the
 *     whole run down;
 *   - all exceptions are watched; those that reach the learner's code are reported;
 *   - the target's output goes to a file that is read at every stop, so "out" is exact;
 *   - System.in is fed one line at a time, when the target actually asks for more, so "inp" is
 *     exact and a program that waits for a line that was not supplied can be reported.
 *
 * Values are read from the fields of the stopped program (arrays, collections, the learner's
 * objects); no code of the learner's is ever run to describe a value.
 *
 * Needs JDK 11 or newer (written against the Java 11 API; tested with JDK 22).
 */
import com.sun.jdi.AbsentInformationException;
import com.sun.jdi.ArrayReference;
import com.sun.jdi.BooleanValue;
import com.sun.jdi.Bootstrap;
import com.sun.jdi.ByteValue;
import com.sun.jdi.CharValue;
import com.sun.jdi.ClassObjectReference;
import com.sun.jdi.ClassType;
import com.sun.jdi.DoubleValue;
import com.sun.jdi.Field;
import com.sun.jdi.FloatValue;
import com.sun.jdi.InterfaceType;
import com.sun.jdi.LocalVariable;
import com.sun.jdi.Location;
import com.sun.jdi.Method;
import com.sun.jdi.ObjectReference;
import com.sun.jdi.PrimitiveValue;
import com.sun.jdi.ReferenceType;
import com.sun.jdi.StackFrame;
import com.sun.jdi.StringReference;
import com.sun.jdi.ThreadReference;
import com.sun.jdi.VMDisconnectedException;
import com.sun.jdi.Value;
import com.sun.jdi.VirtualMachine;
import com.sun.jdi.VoidValue;
import com.sun.jdi.connect.Connector;
import com.sun.jdi.connect.ListeningConnector;
import com.sun.jdi.event.BreakpointEvent;
import com.sun.jdi.event.ClassPrepareEvent;
import com.sun.jdi.event.Event;
import com.sun.jdi.event.EventQueue;
import com.sun.jdi.event.EventSet;
import com.sun.jdi.event.ExceptionEvent;
import com.sun.jdi.event.MethodExitEvent;
import com.sun.jdi.event.VMDeathEvent;
import com.sun.jdi.event.VMDisconnectEvent;
import com.sun.jdi.event.VMStartEvent;
import com.sun.jdi.request.BreakpointRequest;
import com.sun.jdi.request.ClassPrepareRequest;
import com.sun.jdi.request.EventRequest;
import com.sun.jdi.request.EventRequestManager;
import com.sun.jdi.request.ExceptionRequest;
import com.sun.jdi.request.MethodExitRequest;
import com.sun.jdi.request.VMDeathRequest;

import java.io.IOException;
import java.io.OutputStream;
import java.io.PrintWriter;
import java.io.StringWriter;
import java.io.UncheckedIOException;
import java.io.Writer;
import java.lang.reflect.Modifier;
import java.net.URI;
import java.net.URL;
import java.net.URLClassLoader;
import java.nio.ByteBuffer;
import java.nio.CharBuffer;
import java.nio.channels.FileChannel;
import java.nio.charset.CharsetDecoder;
import java.nio.charset.CoderResult;
import java.nio.charset.CodingErrorAction;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.nio.file.StandardCopyOption;
import java.nio.file.StandardOpenOption;
import java.util.ArrayDeque;
import java.util.ArrayList;
import java.util.HashMap;
import java.util.HashSet;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.Set;
import java.util.TreeMap;
import java.util.concurrent.LinkedBlockingQueue;
import java.util.concurrent.TimeUnit;
import java.util.regex.Matcher;
import java.util.regex.Pattern;
import java.util.stream.Stream;

import javax.tools.Diagnostic;
import javax.tools.DiagnosticCollector;
import javax.tools.JavaCompiler;
import javax.tools.JavaFileObject;
import javax.tools.SimpleJavaFileObject;
import javax.tools.StandardJavaFileManager;
import javax.tools.StandardLocation;
import javax.tools.ToolProvider;

public final class JavaTracer {

    // Limits - the same numbers as tracer_runtime.py, so both languages look alike in the interface.
    static final int MAX_ITEMS = 60;         // container elements serialised per value
    static final int MAX_DEPTH = 4;          // nesting depth of plain containers
    static final int MAX_CHAIN = 40;         // how far linked objects are followed
    static final int MAX_NODES = 160;        // objects and containers serialised for one variable
    static final int MAX_REPR = 160;         // characters of text kept per value
    static final int FULL_STACK_DEPTH = 6;   // frames whose locals are all captured at every event
    static final int MAX_OUTPUT = 60000;     // characters of program output kept
    static final int MAX_INVOKES = 4000;     // toString() calls made in the target during one run
    static final int ACC_SYNTHETIC = 0x1000;
    static final String BP = "codelens";

    /** Leaves the event loop early: the step limit was reached or the program waits for input. */
    static final class StopTrace extends RuntimeException {
        private static final long serialVersionUID = 1L;

        StopTrace() {
            super(null, null, false, false);
        }
    }

    // ------------------------------------------------------------------ job
    final String source;
    final String[] sourceLines;
    final String plain;          // the source without comments and literal contents
    final String[] plainLines;
    final List<String> stdinLines = new ArrayList<>();
    final Path resultPath;
    final Path workDir;
    final Path classesDir;
    final int maxEvents;
    final double deadline;
    final boolean interactive;
    final boolean echo;          // show the consumed input lines in the output, as a terminal does
    final Path runDir;           // the program's working directory; java_trace.py put the project's other files there
    final String givenName;      // what the learner called this file ("" when unknown)
    final String nameHint;       // the same without .java, or null
    String unitName;             // the file name the program was compiled under: only its code is traced
    final long started = System.nanoTime();

    // ------------------------------------------------------------------ result
    final Object lock = new Object();
    Writer eventSink;        // the events go to a file as they happen: memory stays small
    int eventCount;
    boolean dropEvents;
    final List<String> inputsUsed = new ArrayList<>();
    final List<Object> inputSpans = new ArrayList<>();
    String status;
    String finalJson;
    Map<String, Object> error;
    List<Object> diagnostics;
    Map<String, Object> waiting;
    boolean written;
    double compileMs;
    double launchMs;

    // ------------------------------------------------------------------ target
    final Set<String> userNames = new HashSet<>();
    String mainClass;
    Process process;
    VirtualMachine vm;
    EventQueue queue;
    EventRequestManager requests;
    ThreadReference mainThread;
    MethodExitRequest exitRequest;
    Output output;
    Feeder feeder;
    volatile boolean timedOut;
    boolean sawDeath;
    Thread loopThread;

    public static void main(String[] args) {
        if (args.length == 1 && args[0].equals("--home")) {
            System.out.print(System.getProperty("java.home"));
            return;
        }
        int code = 0;
        JavaTracer tracer = null;
        try {
            tracer = new JavaTracer(args);
            tracer.run();
        } catch (Throwable problem) {
            code = 1;
            StringWriter text = new StringWriter();
            problem.printStackTrace(new PrintWriter(text));
            System.err.println(text);
            if (tracer != null) {
                tracer.giveUp(problem);
            }
        } finally {
            if (tracer != null) {
                tracer.killTarget();
            }
        }
        System.exit(code);
    }

    JavaTracer(String[] args) throws IOException {
        source = new String(Files.readAllBytes(Path.of(args[0])), StandardCharsets.UTF_8);
        sourceLines = source.split("\r\n|\r|\n", -1);
        plain = withoutComments(source);
        plainLines = plain.split("\r\n|\r|\n", -1);
        String given = new String(Files.readAllBytes(Path.of(args[1])), StandardCharsets.UTF_8);
        int from = 0;
        for (int at = given.indexOf('\n'); at >= 0; at = given.indexOf('\n', from)) {
            stdinLines.add(given.substring(from, at));   // every line ends with \n in this file
            from = at + 1;
        }
        resultPath = Path.of(args[2]);
        workDir = Path.of(args[3]);
        classesDir = workDir.resolve("classes");
        maxEvents = Integer.parseInt(args[4]);
        deadline = Double.parseDouble(args[5]);
        interactive = args[6].equals("1");
        echo = args.length > 7 && args[7].equals("1");
        runDir = workDir.resolve("run");
        givenName = args.length > 8 ? args[8] : "";
        nameHint = givenName.toLowerCase(Locale.ROOT).endsWith(".java")
                ? givenName.substring(0, givenName.length() - 5) : null;
    }

    void run() throws Exception {
        long t0 = System.nanoTime();
        boolean compiled = compile();
        compileMs = (System.nanoTime() - t0) / 1e6;
        if (!compiled) {
            write();
            return;
        }
        mainClass = findMainClass();
        if (mainClass == null) {
            status = "error";
            error = errorInfo("NoMainMethod", "No `public static void main(String[] args)` method was found, "
                    + "so there is nothing to run.", null, new ArrayList<>());
            write();
            return;
        }
        loopThread = Thread.currentThread();
        t0 = System.nanoTime();
        launch();
        launchMs = (System.nanoTime() - t0) / 1e6;
        startWatchdog();
        try {
            eventLoop();
        } catch (StopTrace stop) {
            // status was chosen where the trace stopped
        } catch (VMDisconnectedException gone) {
            // the target went away (finished, or was killed by the watchdog)
        }
        conclude();
    }

    // ------------------------------------------------------------------ compile
    /** The learner's program, kept in memory under the file name its public class asks for. */
    static final class SourceUnit extends SimpleJavaFileObject {
        final String text;

        SourceUnit(String name, String text) {
            super(URI.create("string:///" + name + ".java"), Kind.SOURCE);
            this.text = text;
        }

        @Override
        public CharSequence getCharContent(boolean ignoreEncodingErrors) {
            return text;
        }
    }

    static final Pattern PUBLIC_TYPE = Pattern.compile(
            "\\bpublic\\s+(?:(?:final|abstract|strictfp|sealed|non-sealed|static)\\s+)*"
                    + "(?:class|interface|enum|record)\\s+([A-Za-z_$][\\w$]*)");
    static final Pattern WRONG_FILE = Pattern.compile("is public, should be declared in a file named (\\S+)\\.java");

    boolean compile() throws IOException {
        JavaCompiler compiler = ToolProvider.getSystemJavaCompiler();
        if (compiler == null) {
            status = "unavailable";
            error = errorInfo("ToolchainMissing", "This Java installation has no compiler (a JDK is needed, not a JRE).",
                    null, new ArrayList<>());
            return false;
        }
        String fileName = fileNameFor(plain, nameHint);
        for (int attempt = 0; ; attempt++) {
            Files.createDirectories(classesDir);
            DiagnosticCollector<JavaFileObject> collected = new DiagnosticCollector<>();
            boolean ok;
            SourceUnit program = new SourceUnit(fileName, source);
            List<JavaFileObject> units = new ArrayList<>();
            units.add(program);
            for (Path other : projectFiles()) {   // the other classes of the learner's project
                String name = other.getFileName().toString();
                if (name.toLowerCase(Locale.ROOT).endsWith(".java") && !isProgramFile(name, fileName + ".java")) {
                    units.add(new SourceUnit(name.substring(0, name.length() - 5),
                            new String(Files.readAllBytes(other), StandardCharsets.UTF_8)));
                }
            }
            try (StandardJavaFileManager files = compiler.getStandardFileManager(collected, Locale.ENGLISH,
                    StandardCharsets.UTF_8)) {
                files.setLocation(StandardLocation.CLASS_OUTPUT, List.of(classesDir.toFile()));
                // -g: local variable names; inline string concatenation keeps "a" + b out of the
                // (slow to start) invokedynamic machinery.
                List<String> options = List.of("-g", "-proc:none", "-XDstringConcat=inline", "-Xlint:none");
                ok = compiler.getTask(null, files, collected, options, null, units).call();
            }
            if (ok) {
                unitName = fileName + ".java";
                try (Stream<Path> walk = Files.walk(classesDir)) {
                    walk.filter(p -> p.toString().endsWith(".class")).forEach(p -> {
                        String rel = classesDir.relativize(p).toString().replace('\\', '/');
                        userNames.add(rel.substring(0, rel.length() - 6).replace('/', '.'));
                    });
                }
                return true;
            }
            List<Object> found = new ArrayList<>();
            Map<String, Object> first = null;
            String rename = null;
            for (Diagnostic<? extends JavaFileObject> d : collected.getDiagnostics()) {
                String message = String.valueOf(d.getMessage(Locale.ENGLISH));
                Matcher wrong = WRONG_FILE.matcher(message);
                if (wrong.find() && d.getSource() == program) {
                    rename = wrong.group(1);
                }
                Diagnostic.Kind kind = d.getKind();
                String severity = kind == Diagnostic.Kind.ERROR ? "error"
                        : kind == Diagnostic.Kind.WARNING || kind == Diagnostic.Kind.MANDATORY_WARNING ? "warning"
                        : "note";
                Map<String, Object> entry = new LinkedHashMap<>();
                boolean here = d.getSource() == null || d.getSource() == program;
                if (!here) {   // line numbers are those of the program being traced: name the other file
                    message = d.getSource().getName().replaceFirst("^/", "")
                            + (d.getLineNumber() > 0 ? ":" + d.getLineNumber() : "") + ": " + message;
                }
                entry.put("line", here && d.getLineNumber() > 0 ? (int) d.getLineNumber() : null);
                entry.put("column", here && d.getColumnNumber() > 0 ? (int) d.getColumnNumber() : null);
                entry.put("severity", severity);
                entry.put("message", oneLine(message));
                found.add(entry);
                if (first == null && severity.equals("error")) {
                    first = entry;
                }
            }
            if (attempt == 0 && rename != null && !rename.equals(fileName)) {
                fileName = rename;   // the guess from the text was wrong (a comment, a string): ask javac
                continue;
            }
            status = "compile_error";
            diagnostics = found;
            error = errorInfo("CompileError",
                    first != null ? (String) first.get("message") : "The program could not be compiled.",
                    first != null ? (Integer) first.get("line") : null, new ArrayList<>());
            return false;
        }
    }

    static final Pattern ANY_TYPE = Pattern.compile("\\b(?:class|interface|enum|record)\\s+([A-Za-z_$][\\w$]*)");

    /** A project file that is the program itself (an older copy of it): the text being traced wins. */
    boolean isProgramFile(String name, String unit) {
        return name.equalsIgnoreCase(unit) || name.equalsIgnoreCase(givenName);
    }

    /** The other files of the learner's project (classes to compile along, data the program reads). */
    List<Path> projectFiles() throws IOException {
        List<Path> found = new ArrayList<>();
        if (Files.isDirectory(runDir)) {
            try (Stream<Path> listed = Files.list(runDir)) {
                listed.filter(Files::isRegularFile).sorted().forEach(found::add);
            }
        }
        return found;
    }

    /**
     * The file name (without .java) to compile the program under: its public class, which javac
     * insists on.  Without one any name will do - then the name the learner gave the file, or
     * else the class that holds main, so that a stack trace names a file the learner recognises.
     */
    static String fileNameFor(String plain, String hint) {
        Matcher declared = PUBLIC_TYPE.matcher(plain);
        while (declared.find()) {
            if (depthAt(plain, declared.start()) == 0) {
                return declared.group(1);
            }
        }
        if (hint != null && hint.matches("[A-Za-z_$][\\w$]*")) {
            return hint;
        }
        Matcher main = MAIN_HEADER.matcher(plain);
        int mainAt = main.find() ? main.start() : Integer.MAX_VALUE;
        String name = null;
        Matcher type = ANY_TYPE.matcher(plain);
        while (type.find()) {
            if (depthAt(plain, type.start()) == 0 && (name == null || type.start() < mainAt)) {
                name = type.group(1);
            }
        }
        return name != null ? name : "Main";
    }

    /** How many braces are open at a position of the comment-free text (0: top level). */
    static int depthAt(String plain, int position) {
        int depth = 0;
        for (int i = 0; i < position; i++) {
            char c = plain.charAt(i);
            depth += c == '{' ? 1 : c == '}' ? -1 : 0;
        }
        return depth;
    }

    /**
     * The source with comments and the contents of string and character literals blanked out
     * (same length, same line breaks), so that looking for names in it is not misled by them.
     */
    static String withoutComments(String source) {
        StringBuilder out = new StringBuilder(source);
        int n = source.length();
        int i = 0;
        while (i < n) {
            char c = source.charAt(i);
            if (c == '/' && i + 1 < n && source.charAt(i + 1) == '/') {
                while (i < n && source.charAt(i) != '\n' && source.charAt(i) != '\r') {
                    out.setCharAt(i++, ' ');
                }
            } else if (c == '/' && i + 1 < n && source.charAt(i + 1) == '*') {
                int end = source.indexOf("*/", i + 2);
                end = end < 0 ? n : end + 2;
                for (; i < end; i++) {
                    if (source.charAt(i) != '\n' && source.charAt(i) != '\r') {
                        out.setCharAt(i, ' ');
                    }
                }
            } else if (c == '"' && source.startsWith("\"\"\"", i)) {
                int end = source.indexOf("\"\"\"", i + 3);
                end = end < 0 ? n : end + 3;
                for (i += 3; i < end - 3; i++) {
                    if (source.charAt(i) != '\n' && source.charAt(i) != '\r') {
                        out.setCharAt(i, ' ');
                    }
                }
                i = end;
            } else if (c == '"' || c == '\'') {
                i++;
                while (i < n && source.charAt(i) != c && source.charAt(i) != '\n') {
                    if (source.charAt(i) == '\\' && i + 1 < n && source.charAt(i + 1) != '\n') {
                        out.setCharAt(i++, ' ');
                    }
                    out.setCharAt(i++, ' ');
                }
                i++;
            } else {
                i++;
            }
        }
        return out.toString();
    }

    /** "cannot find symbol\n  symbol:   variable x\n  location: class Main" on one line. */
    static String oneLine(String message) {
        String[] parts = message.strip().split("\\R");
        StringBuilder text = new StringBuilder(parts[0].strip());
        List<String> details = new ArrayList<>();
        for (int i = 1; i < parts.length; i++) {
            String detail = parts[i].strip().replaceAll("\\s+", " ");
            if (!detail.isEmpty()) {
                details.add(detail);
            }
        }
        if (!details.isEmpty()) {
            text.append(" (").append(String.join(", ", details)).append(")");
        }
        return shorten(text.toString(), 400);
    }

    /** The class to start: the one that declares main (the public class first, then source order). */
    String findMainClass() throws IOException {
        List<String> candidates = new ArrayList<>();
        URL[] path = {classesDir.toUri().toURL()};
        try (URLClassLoader loader = new URLClassLoader(path, ClassLoader.getPlatformClassLoader())) {
            for (String name : userNames) {
                try {
                    Class<?> type = Class.forName(name, false, loader);   // loaded, never initialised
                    java.lang.reflect.Method main = type.getDeclaredMethod("main", String[].class);
                    int flags = main.getModifiers();
                    if (Modifier.isStatic(flags) && Modifier.isPublic(flags) && main.getReturnType() == void.class) {
                        candidates.add(name);
                    }
                } catch (Throwable notThisOne) {
                    // no main here
                }
            }
        }
        String best = null;
        int bestAt = Integer.MAX_VALUE;
        Matcher isPublic = PUBLIC_TYPE.matcher(plain);
        String publicType = isPublic.find() && depthAt(plain, isPublic.start()) == 0 ? isPublic.group(1) : null;
        for (String name : candidates) {
            String simple = name.substring(Math.max(name.lastIndexOf('.'), name.lastIndexOf('$')) + 1);
            Matcher at = Pattern.compile("\\b(?:class|interface|enum|record)\\s+" + Pattern.quote(simple) + "\\b")
                    .matcher(plain);
            int position = at.find() ? at.start() : Integer.MAX_VALUE - 1;
            if (simple.equals(publicType) && !name.contains("$")) {
                position = -1;
            }
            if (position < bestAt || (position == bestAt && name.compareTo(best) < 0)) {
                best = name;
                bestAt = position;
            }
        }
        return best;
    }

    // ------------------------------------------------------------------ launch
    void launch() throws Exception {
        ListeningConnector connector = null;
        for (ListeningConnector c : Bootstrap.virtualMachineManager().listeningConnectors()) {
            if (c.name().equals("com.sun.jdi.SocketListen")) {
                connector = c;
            }
        }
        if (connector == null) {
            throw new IllegalStateException("this JDK has no socket debug connector");
        }
        Map<String, Connector.Argument> args = connector.defaultArguments();
        args.get("localAddress").setValue("127.0.0.1");   // loopback only: nothing leaves this machine
        args.get("timeout").setValue("20000");
        String address = connector.startListening(args);
        String port = address.substring(address.lastIndexOf(':') + 1);

        Files.createDirectories(runDir);
        Path outFile = workDir.resolve("output.bin");
        List<String> command = new ArrayList<>();
        command.add(Path.of(System.getProperty("java.home"), "bin", "java").toString());
        command.add("-agentlib:jdwp=transport=dt_socket,server=n,suspend=y,address=127.0.0.1:" + port);
        command.addAll(List.of("-XX:+UseSerialGC", "-XX:TieredStopAtLevel=1", "-Xshare:auto", "-Xmx256m",
                "-Dfile.encoding=UTF-8", "-Dstdout.encoding=UTF-8", "-Dstderr.encoding=UTF-8",
                "-cp", classesDir.toString(), mainClass));
        ProcessBuilder builder = new ProcessBuilder(command);
        builder.directory(runDir.toFile());
        builder.redirectErrorStream(true);          // one stream, in the order things were printed
        builder.redirectOutput(outFile.toFile());   // a file: readable at any moment, never blocks the target
        process = builder.start();
        // java_trace.py stops this process itself, should the tracer ever die without doing so
        Files.write(workDir.resolve("target.pid"), Long.toString(process.pid()).getBytes(StandardCharsets.UTF_8));
        output = new Output(outFile);
        feeder = new Feeder(process.getOutputStream());
        feeder.start();

        final ListeningConnector listening = connector;
        process.onExit().thenRun(() -> {
            if (vm == null) {   // died before it connected: do not wait for the accept timeout
                try {
                    listening.stopListening(args);
                } catch (Exception ignored) {
                    // already closed
                }
            }
        });
        VirtualMachine connected;
        try {
            connected = connector.accept(args);
        } catch (Exception failed) {
            output.drain(true);
            throw new IllegalStateException("the Java program could not be started: " + failed
                    + " | " + output.text.toString().strip(), failed);
        }
        vm = connected;
        try {
            connector.stopListening(args);
        } catch (Exception ignored) {
            // already closed
        }
        queue = vm.eventQueue();
        requests = vm.eventRequestManager();
    }

    void startWatchdog() {
        Thread dog = new Thread(() -> {
            try {
                Thread.sleep((long) (deadline * 1000));
            } catch (InterruptedException e) {
                return;
            }
            timedOut = true;
            killTarget();   // the event loop sees the connection drop and writes the result
            try {
                loopThread.join(3000);
            } catch (InterruptedException ignored) {
                // fall through
            }
            synchronized (lock) {
                if (!written) {   // the event loop is stuck: write what there is
                    status = "timeout";
                    try {
                        write();
                    } catch (IOException ignored) {
                        // nothing more can be done
                    }
                    Runtime.getRuntime().halt(0);
                }
            }
        }, "deadline");
        dog.setDaemon(true);
        dog.start();
    }

    void killTarget() {
        Process p = process;
        if (p != null && p.isAlive()) {
            p.destroyForcibly();
            try {
                p.waitFor(5, TimeUnit.SECONDS);
            } catch (InterruptedException ignored) {
                Thread.currentThread().interrupt();
            }
        }
    }

    // ------------------------------------------------------------------ program output
    /** Reads what the target has printed so far (its stdout and stderr are redirected to a file). */
    static final class Output {
        final FileChannel channel;
        final CharsetDecoder decoder = StandardCharsets.UTF_8.newDecoder()
                .onMalformedInput(CodingErrorAction.REPLACE).onUnmappableCharacter(CodingErrorAction.REPLACE);
        final ByteBuffer bytes = ByteBuffer.allocate(16384);
        final CharBuffer chars = CharBuffer.allocate(16384);
        final StringBuilder text = new StringBuilder();
        int size;              // characters (code points) kept - what Python's len() will say
        boolean truncated;
        boolean heldReturn;    // a \r that may be the first half of \r\n
        boolean ended;

        Output(Path file) throws IOException {
            channel = FileChannel.open(file, StandardOpenOption.READ);
        }

        void drain(boolean end) {
            if (ended) {
                return;
            }
            try {
                while (channel.read(bytes) > 0) {
                    bytes.flip();
                    decode(false);
                    bytes.compact();
                }
                if (end) {
                    ended = true;
                    bytes.flip();
                    decode(true);
                    decoder.flush(chars);
                    emit();
                    if (heldReturn) {
                        heldReturn = false;
                        keep('\r');
                    }
                    channel.close();
                }
            } catch (IOException unreadable) {
                // keep what was read so far
            }
        }

        private void decode(boolean end) {
            CoderResult result;
            do {
                result = decoder.decode(bytes, chars, end);
                emit();
            } while (result.isOverflow());
        }

        private void emit() {
            chars.flip();
            while (chars.hasRemaining()) {
                char c = chars.get();
                if (heldReturn) {
                    heldReturn = false;
                    if (c != '\n') {
                        keep('\r');
                    }
                }
                if (c == '\r') {
                    heldReturn = true;   // Windows line ends become plain \n
                } else {
                    keep(c);
                }
            }
            chars.clear();
        }

        private void keep(char c) {
            boolean secondHalf = Character.isLowSurrogate(c) && text.length() > 0
                    && Character.isHighSurrogate(text.charAt(text.length() - 1));
            if (size >= MAX_OUTPUT && !secondHalf) {
                truncated = true;
                return;
            }
            text.append(c);
            if (!secondHalf) {
                size++;
            }
        }

        int readMark;          // where the output stood when input was last handed over

        /** Input the learner "typed": shown the way a terminal shows it, followed by a line break. */
        void typed(String line) {
            if (heldReturn) {
                heldReturn = false;
                keep('\r');
            }
            for (int i = 0; i < line.length(); i++) {
                keep(line.charAt(i));
            }
            keep('\n');
        }

        /**
         * The prompt of a pending read: what was printed on the current line.  Without echo no
         * line break follows an answer, so the text in front of the previous read is left out too.
         */
        String pending() {
            int at = Math.max(text.lastIndexOf("\n") + 1, Math.min(readMark, text.length()));
            return text.substring(at);
        }
    }

    // ------------------------------------------------------------------ program input
    /** Writes to the target's System.in from its own thread, so a full pipe never blocks the tracer. */
    static final class Feeder extends Thread {
        static final byte[] END = new byte[0];
        final LinkedBlockingQueue<byte[]> pending = new LinkedBlockingQueue<>();
        final OutputStream pipe;
        boolean closed;

        Feeder(OutputStream pipe) {
            super("stdin");
            this.pipe = pipe;
            setDaemon(true);
        }

        void send(String text) {
            pending.add(text.getBytes(StandardCharsets.UTF_8));
        }

        void end() {
            if (!closed) {
                closed = true;
                pending.add(END);
            }
        }

        @Override
        public void run() {
            try {
                while (true) {
                    byte[] next = pending.take();
                    if (next == END) {
                        pipe.close();
                        return;
                    }
                    pipe.write(next);
                    pipe.flush();
                }
            } catch (IOException | InterruptedException done) {
                // the target is gone
            }
        }
    }

    Field stdinFdField;
    ObjectReference stdinFd;
    int nextInput;
    static final Object STDIN_READ = new Object();
    static final Object CATCH_SITE = new Object();

    /** Breakpoints on FileInputStream.read*: the moment the target asks the operating system for input. */
    void watchStdin() {
        int watched = 0;
        try {
            List<ReferenceType> streams = vm.classesByName("java.io.FileInputStream");
            List<ReferenceType> descriptors = vm.classesByName("java.io.FileDescriptor");
            Field in = descriptors.isEmpty() ? null : descriptors.get(0).fieldByName("in");
            stdinFdField = streams.isEmpty() ? null : streams.get(0).fieldByName("fd");
            if (in != null && stdinFdField != null) {
                stdinFd = (ObjectReference) descriptors.get(0).getValue(in);
                for (Method method : streams.get(0).methodsByName("read")) {
                    if (method.isNative() || method.isAbstract() || method.location() == null) {
                        continue;
                    }
                    BreakpointRequest request = requests.createBreakpointRequest(method.location());
                    request.setSuspendPolicy(EventRequest.SUSPEND_ALL);
                    request.putProperty(BP, STDIN_READ);
                    request.enable();
                    watched++;
                }
            }
        } catch (RuntimeException unsupported) {
            if (unsupported instanceof VMDisconnectedException) {
                throw unsupported;
            }
            watched = 0;
        }
        if (stdinFd == null || watched == 0) {
            stdinFd = null;
            // Unknown JDK internals: hand over everything at once; a missing line then reads as end of input.
            for (String line : stdinLines) {
                feeder.send(line + "\n");
                inputsUsed.add(line);
            }
            nextInput = stdinLines.size();
            feeder.end();
        }
    }

    void onStdinRead(BreakpointEvent event) throws Exception {
        ThreadReference thread = event.thread();
        ObjectReference stream = thread.frame(0).thisObject();
        if (stream == null || stdinFd == null || !stdinFd.equals(stream.getValue(stdinFdField))) {
            return;   // some other file
        }
        if (nextInput < stdinLines.size()) {
            String line = stdinLines.get(nextInput++);
            inputsUsed.add(line);
            feeder.send(line + "\n");
            output.drain(false);
            if (echo) {
                int start = output.size;
                output.typed(line);
                inputSpans.add(List.of(start, start + line.codePointCount(0, line.length())));
            }
            output.readMark = output.text.length();
            return;
        }
        if (!interactive) {
            feeder.end();   // no more input: the read returns "end of file"
            return;
        }
        // Every supplied line is used up and the program asks for another one: stop here, exactly
        // where a terminal would wait, and report the state so the learner can be asked.
        Snap state;
        if (thread.equals(mainThread)) {
            canInvoke = true;
            List<StackFrame> frames = thread.frames();
            reconcile(frames);
            state = snapshot(frames);
        } else {
            state = snapshot(null);
        }
        finalJson = stateJson(state.frames, state.out, state.inp);
        waiting = new LinkedHashMap<>();
        waiting.put("prompt", output.pending());
        status = "needs_input";
        throw new StopTrace();
    }

    // ------------------------------------------------------------------ the learner's code
    /** A traced method of the learner's program. */
    static final class MethodInfo {
        final Method method;
        final String func;
        final int declared;   // the line of its header

        MethodInfo(Method method, String func, int declared) {
            this.method = method;
            this.func = func;
            this.declared = declared;
        }
    }

    /** What a breakpoint in the learner's code stands for. */
    static final class Point {
        final MethodInfo owner;
        final Location location;
        boolean line;       // first instruction of a source line
        boolean jump;       // reached by a jump from another line
        boolean ret;        // a return instruction
        boolean voidRet;

        Point(MethodInfo owner, Location location) {
            this.owner = owner;
            this.location = location;
        }
    }

    /** One activation of a traced method. */
    static final class Frame {
        final int id;
        final MethodInfo info;
        final int depth;    // position in the thread's stack, counted from the bottom
        int line;           // the line this frame was last reported on

        Frame(int id, MethodInfo info, int depth) {
            this.id = id;
            this.info = info;
            this.depth = depth;
        }
    }

    /** Static fields of one class, shown in the "<module>" frame. */
    static final class Statics {
        final ReferenceType type;
        final List<Field> fields;
        final String prefix;

        Statics(ReferenceType type, List<Field> fields, String prefix) {
            this.type = type;
            this.fields = fields;
            this.prefix = prefix;
        }
    }

    final Map<Method, MethodInfo> methods = new HashMap<>();
    final Map<Location, Point> points = new HashMap<>();
    final Set<Location> catchSites = new HashSet<>();
    final List<Statics> statics = new ArrayList<>();
    final ArrayList<Frame> stack = new ArrayList<>();
    int nextFrameId = 2;      // 0 is "<module>", 1 is kept for main
    boolean mainEntered;
    int entryLine;
    Snap pendingReturn;
    long lastException = -1;
    final Map<Long, Map<String, Object>> exceptionsSeen = new HashMap<>();
    Map<String, Object> pendingError;
    String lastModuleLocals = "{}";
    String finalModuleLocals;

    void eventLoop() throws Exception {
        while (true) {
            EventSet set = queue.remove();
            fieldCache.clear();
            arrayCache.clear();
            canInvoke = false;
            boolean connected = true;
            for (Event event : set) {
                if (event instanceof VMDisconnectEvent) {
                    connected = false;
                } else if (event instanceof BreakpointEvent) {
                    onBreakpoint((BreakpointEvent) event);
                } else if (event instanceof MethodExitEvent) {
                    onMethodExit((MethodExitEvent) event);
                } else if (event instanceof ExceptionEvent) {
                    onException((ExceptionEvent) event);
                } else if (event instanceof ClassPrepareEvent) {
                    instrument(((ClassPrepareEvent) event).referenceType());
                } else if (event instanceof VMStartEvent) {
                    onStart((VMStartEvent) event);
                } else if (event instanceof VMDeathEvent) {
                    onDeath(event);
                }
            }
            if (!connected) {
                return;
            }
            canInvoke = false;
            set.resume();
        }
    }

    void onStart(VMStartEvent event) {
        mainThread = event.thread();
        for (String name : userNames) {
            ClassPrepareRequest prepared = requests.createClassPrepareRequest();
            prepared.addClassFilter(name);
            prepared.setSuspendPolicy(EventRequest.SUSPEND_ALL);
            prepared.enable();
        }
        ExceptionRequest thrown = requests.createExceptionRequest(null, true, true);
        thrown.addThreadFilter(mainThread);
        thrown.setSuspendPolicy(EventRequest.SUSPEND_ALL);
        thrown.enable();
        VMDeathRequest death = requests.createVMDeathRequest();
        death.setSuspendPolicy(EventRequest.SUSPEND_ALL);
        death.enable();
        exitRequest = requests.createMethodExitRequest();
        exitRequest.addThreadFilter(mainThread);
        exitRequest.setSuspendPolicy(EventRequest.SUSPEND_ALL);
        watchStdin();
    }

    void onDeath(Event event) {
        sawDeath = true;
        if (event.request() == null || finalModuleLocals != null) {
            return;   // only the requested event stops the dying VM so that it can be read
        }
        try {
            output.drain(false);
            finalModuleLocals = Json.write(moduleLocals());
        } catch (RuntimeException unreadable) {
            if (unreadable instanceof VMDisconnectedException) {
                throw unreadable;
            }
        }
    }

    /** A class of the learner's program was loaded: put the breakpoints in. */
    void instrument(ReferenceType type) {
        if (!userNames.contains(type.name()) || (type.modifiers() & ACC_SYNTHETIC) != 0) {
            return;
        }
        try {
            if (!type.sourceName().equals(unitName)) {
                return;   // a class from another file of the project: its lines are not this file's lines
            }
        } catch (AbsentInformationException unknown) {
            return;
        }
        List<Field> shown = new ArrayList<>();
        for (Field field : type.fields()) {
            if (field.isStatic() && !field.isSynthetic() && !field.isEnumConstant()) {
                shown.add(field);
            }
        }
        if (!shown.isEmpty()) {
            String prefix = type.name().equals(mainClass) ? "" : simpleName(type.name()) + ".";
            statics.add(new Statics(type, shown, prefix));
        }
        for (Method method : type.methods()) {
            learnerToString |= method.name().equals("toString") && method.argumentTypeNames().isEmpty();
            if (method.isAbstract() || method.isNative()) {
                continue;
            }
            if ((method.isSynthetic() || method.isBridge()) && !method.name().startsWith("lambda$")) {
                continue;   // compiler helpers; the bodies of lambdas are the learner's own lines
            }
            List<Location> lines;
            try {
                lines = method.allLineLocations();
            } catch (AbsentInformationException noLines) {
                continue;
            }
            if (lines.isEmpty() || generated(method, type, lines)) {
                continue;
            }
            MethodInfo info = new MethodInfo(method, funcName(method, type), declarationLine(method, type));
            methods.put(method, info);
            TreeMap<Long, Point> here = new TreeMap<>();
            for (Location location : lines) {
                here.computeIfAbsent(location.codeIndex(), k -> new Point(info, location)).line = true;
            }
            try {
                byte[] code = method.bytecodes();
                for (int pc = 0; pc < code.length; pc += instructionLength(code, pc)) {
                    int op = code[pc] & 0xff;
                    if (op >= 0xac && op <= 0xb1) {   // ireturn lreturn freturn dreturn areturn return
                        Location at = method.locationOfCodeIndex(pc);
                        if (at != null) {
                            Point point = here.computeIfAbsent((long) pc, k -> new Point(info, at));
                            point.ret = true;
                            point.voidRet = op == 0xb1;
                        }
                        continue;
                    }
                    // A jump that lands in the middle of another line's code starts that line
                    // again without passing its first instruction - e.g. the end of a for-each
                    // body going back to hasNext().  The landing place becomes a stop as well.
                    for (int target : jumpTargets(code, pc)) {
                        Point known = here.get((long) target);
                        if (known != null && known.line) {
                            continue;
                        }
                        Location from = method.locationOfCodeIndex(pc);
                        Location to = method.locationOfCodeIndex(target);
                        if (from != null && to != null && from.lineNumber() != to.lineNumber()) {
                            here.computeIfAbsent((long) target, k -> new Point(info, to)).jump = true;
                        }
                    }
                }
                for (Map.Entry<Long, Point> entry : here.entrySet()) {
                    // The "}" that closes a loop body may own nothing but the jump back: not a
                    // step of the program, the loop header that follows is.
                    int op = code[entry.getKey().intValue()] & 0xff;
                    Point point = entry.getValue();
                    if (point.line && (op == 0xa7 || op == 0xc8)
                            && CLOSING_ONLY.matcher(plainText(point.location.lineNumber())).matches()) {
                        point.line = false;
                    }
                }
            } catch (RuntimeException unreadable) {
                if (unreadable instanceof VMDisconnectedException) {
                    throw unreadable;
                }
                // without them returns are not reported, the rest of the trace still works
            }
            for (Point point : here.values()) {
                if (!(point.line || point.ret || point.jump)) {
                    continue;
                }
                BreakpointRequest request = requests.createBreakpointRequest(point.location);
                request.setSuspendPolicy(EventRequest.SUSPEND_ALL);
                request.putProperty(BP, point);
                request.enable();
                points.put(point.location, point);
            }
        }
    }

    /**
     * Code the compiler added and the learner never wrote: a default constructor, and what an
     * enum needs to create its constants.  Following it would show calls into "nothing".
     */
    boolean generated(Method method, ReferenceType type, List<Location> lines) {
        boolean isEnum = type instanceof ClassType && ((ClassType) type).isEnum();
        String name = method.name();
        if (isEnum && (name.equals("<clinit>") || name.equals("values") || name.equals("valueOf"))) {
            return true;
        }
        if (!name.equals("<init>")) {
            return false;
        }
        int line = lines.get(0).lineNumber();
        for (Location location : lines) {
            if (location.lineNumber() != line) {
                return false;   // field initialisers or a body: the learner's own lines
            }
        }
        // A constructor that was written out has its name in front of a parenthesis on that line.
        String declared = "(?<![\\w$])" + Pattern.quote(simpleName(type.name())) + "\\s*\\(";
        String text = line >= 1 && line <= plainLines.length ? plainLines[line - 1] : "";
        return !Pattern.compile(declared).matcher(text).find();
    }

    static final Pattern CLOSING_ONLY = Pattern.compile("[\\s})\\];]*");

    String plainText(int line) {
        return line >= 1 && line <= plainLines.length ? plainLines[line - 1] : "";
    }

    /** Where the instruction at pc may jump to (empty for everything that is not a branch). */
    static int[] jumpTargets(byte[] code, int pc) {
        int op = code[pc] & 0xff;
        if ((op >= 0x99 && op <= 0xa8) || op == 0xc6 || op == 0xc7) {   // if*, goto, jsr, ifnull, ifnonnull
            return new int[]{pc + (short) ((code[pc + 1] & 0xff) << 8 | (code[pc + 2] & 0xff))};
        }
        if (op == 0xc8 || op == 0xc9) {   // goto_w, jsr_w
            return new int[]{pc + int32(code, pc + 1)};
        }
        if (op == 0xaa || op == 0xab) {   // tableswitch, lookupswitch
            int base = (pc + 4) & ~3;
            int count = op == 0xaa ? int32(code, base + 8) - int32(code, base + 4) + 1 : int32(code, base + 4);
            int[] targets = new int[count + 1];
            targets[0] = pc + int32(code, base);
            for (int i = 0; i < count; i++) {
                targets[i + 1] = pc + int32(code, op == 0xaa ? base + 12 + 4 * i : base + 12 + 8 * i);
            }
            return targets;
        }
        return NO_TARGETS;
    }

    static final int[] NO_TARGETS = new int[0];

    static int instructionLength(byte[] code, int pc) {
        int op = code[pc] & 0xff;
        switch (op) {
            case 0x10: case 0x12: case 0x15: case 0x16: case 0x17: case 0x18: case 0x19:
            case 0x36: case 0x37: case 0x38: case 0x39: case 0x3a: case 0xa9: case 0xbc:
                return 2;
            case 0x11: case 0x13: case 0x14: case 0x84: case 0xb2: case 0xb3: case 0xb4: case 0xb5:
            case 0xb6: case 0xb7: case 0xb8: case 0xbb: case 0xbd: case 0xc0: case 0xc1: case 0xc6: case 0xc7:
                return 3;
            case 0xc5:
                return 4;
            case 0xb9: case 0xba: case 0xc8: case 0xc9:
                return 5;
            case 0xc4:   // wide
                return (code[pc + 1] & 0xff) == 0x84 ? 6 : 4;
            case 0xaa: { // tableswitch
                int base = (pc + 4) & ~3;
                int low = int32(code, base + 4);
                int high = int32(code, base + 8);
                return base + 12 + (high - low + 1) * 4 - pc;
            }
            case 0xab: { // lookupswitch
                int base = (pc + 4) & ~3;
                return base + 8 + int32(code, base + 4) * 8 - pc;
            }
            default:
                return op >= 0x99 && op <= 0xa8 ? 3 : 1;   // branches : everything else
        }
    }

    static int int32(byte[] code, int at) {
        return (code[at] & 0xff) << 24 | (code[at + 1] & 0xff) << 16 | (code[at + 2] & 0xff) << 8 | (code[at + 3] & 0xff);
    }

    /** Constructors are named after their class ("Node"), other methods by their own name. */
    static String funcName(Method method, ReferenceType type) {
        String name = method.name();
        if (name.equals("<init>")) {
            return simpleName(type.name());
        }
        return name.startsWith("lambda$") ? "<lambda>" : name;
    }

    static String simpleName(String binary) {
        String name = binary.substring(binary.lastIndexOf('.') + 1);
        int slash = name.indexOf('/');
        if (slash >= 0) {
            name = name.substring(0, slash);   // hidden classes: Main$$Lambda/0x0000...
        }
        int dollar = name.lastIndexOf('$');
        if (dollar >= 0 && dollar + 1 < name.length() && !Character.isDigit(name.charAt(dollar + 1))) {
            name = name.substring(dollar + 1);   // Outer$Inner -> Inner, an anonymous Outer$1 stays
        }
        return name;
    }

    /** Forget frames that are gone (unwound by an exception - those leave without an event). */
    void reconcile(List<StackFrame> frames) {
        int count = frames.size();
        while (!stack.isEmpty()) {
            Frame top = stack.get(stack.size() - 1);
            if (top.depth < count && frames.get(count - 1 - top.depth).location().method().equals(top.info.method)) {
                return;
            }
            stack.remove(stack.size() - 1);
        }
    }

    void checkLimit() {
        if (eventCount >= maxEvents) {
            status = "step_limit";
            throw new StopTrace();
        }
    }

    static final Pattern MAIN_HEADER = Pattern.compile("\\bmain\\s*\\(");

    /**
     * The line a method is declared on.  The debug information only knows its first statement,
     * so the header is looked for in the text at and above it: the method's name in front of a
     * parenthesis, on a line that is not itself a statement.
     */
    int declarationLine(Method method, ReferenceType type) {
        int first = method.location().lineNumber();
        String name = method.name().equals("<init>") ? simpleName(type.name()) : method.name();
        if (name.startsWith("<") || name.startsWith("lambda$")) {
            return first;
        }
        Pattern header = Pattern.compile("(?<![\\w$.])" + Pattern.quote(name) + "\\s*\\(");
        for (int line = Math.min(first, plainLines.length); line >= 1 && line > first - 40; line--) {
            String text = plainLines[line - 1].strip();
            if (header.matcher(text).find() && !text.endsWith(";")) {
                return line;
            }
        }
        return first;
    }

    boolean isMain(Method method) {
        return method.name().equals("main") && method.isStatic()
                && method.signature().equals("([Ljava/lang/String;)V")
                && method.declaringType().name().equals(mainClass);
    }

    /**
     * The line of the "<module>" frame: where main is declared.  That frame stands for the JVM
     * starting the program, as Python's module level does with a call of main().
     */
    int entryLine() {
        if (entryLine > 0) {
            return entryLine;
        }
        for (MethodInfo info : methods.values()) {
            if (isMain(info.method)) {
                entryLine = info.declared;
                return entryLine;
            }
        }
        for (int line = 1; line <= plainLines.length; line++) {   // main's class is not loaded yet
            if (MAIN_HEADER.matcher(plainLines[line - 1]).find()) {
                return line;
            }
        }
        return 1;
    }

    static String moduleFrame(int line, String locals) {
        return "{\"id\":0,\"func\":\"<module>\",\"line\":" + line + ",\"locals\":" + locals + "}";
    }

    void record(String kind, int line, Frame frame, Snap snap, String extra) {
        checkLimit();
        if (eventCount == 0) {
            // The trace opens in the "<module>" frame, on the line that declares main: the next
            // event is the first call, so this reads as "the program starts: main is called".
            String opening = "{\"ev\":\"line\",\"line\":" + entryLine() + ",\"fid\":0,\"func\":\"<module>\",\"frames\":["
                    + moduleFrame(entryLine(), lastModuleLocals) + "],\"out\":" + snap.out + ",\"inp\":" + snap.inp + "}";
            addEvent(opening);
            checkLimit();
        }
        StringBuilder event = new StringBuilder(snap.frames.length() + 120);
        event.append("{\"ev\":\"").append(kind).append("\",\"line\":").append(line)
                .append(",\"fid\":").append(frame.id).append(",\"func\":").append(Json.quote(frame.info.func))
                .append(",\"frames\":").append(snap.frames)
                .append(",\"out\":").append(snap.out).append(",\"inp\":").append(snap.inp);
        if (extra != null) {
            event.append(',').append(extra);
        }
        event.append('}');
        addEvent(event.toString());
    }

    void onBreakpoint(BreakpointEvent event) throws Exception {
        Object tag = event.request().getProperty(BP);
        if (tag == STDIN_READ) {
            onStdinRead(event);
            return;
        }
        ThreadReference thread = event.thread();
        if (!thread.equals(mainThread)) {
            return;   // only the main thread is traced
        }
        List<StackFrame> frames = thread.frames();
        reconcile(frames);
        if (tag == CATCH_SITE) {   // its only job was to stop here, before new frames can appear
            catchSites.remove(event.location());
            requests.deleteEventRequest(event.request());
            return;
        }
        Point point = (Point) tag;
        checkLimit();
        canInvoke = true;
        int depth = frames.size() - 1;
        int line = event.location().lineNumber();
        Frame top = stack.isEmpty() ? null : stack.get(stack.size() - 1);
        Snap snap = null;
        if (top == null || top.depth != depth) {
            // main is frame 1 whatever ran before it (static initialisers): build_trace looks
            // for the program's variables in that frame
            boolean entry = !mainEntered && isMain(point.owner.method);
            mainEntered |= entry;
            top = new Frame(entry ? 1 : nextFrameId++, point.owner, depth);
            stack.add(top);
            snap = snapshot(frames);
            record("call", point.owner.declared, top, snap, null);
        }
        if (point.line || (point.jump && top.line != line)) {
            if (snap == null) {
                snap = snapshot(frames);
            }
            record("line", line, top, snap, null);
            top.line = line;
        }
        if (point.ret) {
            if (snap == null) {
                snap = snapshot(frames);
            }
            if (point.voidRet) {
                record("return", line, top, snap, "\"ret\":{\"t\":\"void\",\"r\":\"void\"}");
                stack.remove(stack.size() - 1);
            } else {
                pendingReturn = snap;    // the value comes with the method-exit event that follows
                exitRequest.enable();
            }
        }
    }

    void onMethodExit(MethodExitEvent event) {
        exitRequest.disable();
        Snap snap = pendingReturn;
        pendingReturn = null;
        if (snap == null || stack.isEmpty() || !event.thread().equals(mainThread)) {
            return;
        }
        Frame top = stack.get(stack.size() - 1);
        if (!event.method().equals(top.info.method)) {
            return;
        }
        canInvoke = true;
        int line = event.location().lineNumber();
        String value = Json.write(serialize(event.returnValue()));
        record("return", line, top, snap, "\"ret\":" + value);
        stack.remove(stack.size() - 1);
    }

    void onException(ExceptionEvent event) throws Exception {
        ThreadReference thread = event.thread();
        if (!thread.equals(mainThread)) {
            return;
        }
        reconcile(thread.frames());
        Location caught = event.catchLocation();
        if (!stack.isEmpty()) {
            boolean byLearner = caught != null && methods.containsKey(caught.method());
            if (caught == null || byLearner) {
                checkLimit();
                canInvoke = true;
                ObjectReference exception = event.exception();
                long key = exception.uniqueID();
                boolean first = key != lastException;
                lastException = key;
                Map<String, Object> seen = exceptionsSeen.get(key);
                String type = simpleName(exception.referenceType().name());
                String message = seen != null ? (String) seen.get("message") : messageOf(exception);
                List<StackFrame> frames = thread.frames();   // asking for the message may have run code
                Frame top = stack.get(stack.size() - 1);
                int line = frames.get(frames.size() - 1 - top.depth).location().lineNumber();
                Snap snap = snapshot(frames);
                if (seen == null) {
                    keep.add(exception);
                    List<Object> traceback = new ArrayList<>();
                    for (int i = 0; i < stack.size(); i++) {
                        Map<String, Object> entry = new LinkedHashMap<>();
                        entry.put("line", snap.lines[i]);
                        entry.put("func", stack.get(i).info.func);
                        entry.put("code", sourceLine(snap.lines[i]));
                        traceback.add(entry);
                    }
                    seen = errorInfo(type, message, line, traceback);
                    exceptionsSeen.put(key, seen);
                }
                Map<String, Object> exc = new LinkedHashMap<>();
                exc.put("type", type);
                exc.put("msg", shorten(message, 300));
                record("exception", line, top, snap, "\"exc\":" + Json.write(exc) + ",\"first\":" + first);
                if (caught == null && !(pendingError != null && type.equals("ExceptionInInitializerError"))) {
                    pendingError = seen;   // nobody catches it: this is what ends the program
                }
            }
        }
        if (caught != null && !stack.isEmpty() && !points.containsKey(caught) && catchSites.add(caught)) {
            // Frames above the handler disappear without an event.  A stop at the handler makes
            // sure that is noticed before a new call could reuse their place in the stack.
            BreakpointRequest request = requests.createBreakpointRequest(caught);
            request.setSuspendPolicy(EventRequest.SUSPEND_ALL);
            request.putProperty(BP, CATCH_SITE);
            request.enable();
        }
    }

    Field detailMessage;

    String messageOf(ObjectReference exception) {
        try {
            ReferenceType type = exception.referenceType();
            if (detailMessage == null) {
                detailMessage = vm.classesByName("java.lang.Throwable").get(0).fieldByName("detailMessage");
            }
            Value text = exception.getValue(detailMessage);
            if (text == null && type.name().equals("java.lang.NullPointerException")) {
                // the helpful "because x is null" text is only computed on demand
                Method getMessage = ((ClassType) type).concreteMethodByName("getMessage", "()Ljava/lang/String;");
                text = invoke(exception, getMessage);
            }
            return text instanceof StringReference ? ((StringReference) text).value() : "";
        } catch (RuntimeException unreadable) {
            if (unreadable instanceof VMDisconnectedException) {
                throw unreadable;
            }
            return "";
        }
    }

    String sourceLine(int line) {
        return line >= 1 && line <= sourceLines.length ? sourceLines[line - 1].strip() : "";
    }

    static Map<String, Object> errorInfo(String type, String message, Integer line, List<Object> traceback) {
        Map<String, Object> info = new LinkedHashMap<>();
        info.put("type", type);
        info.put("message", shorten(message == null ? "" : message, 400));
        info.put("line", line);
        int total = traceback.size();
        info.put("traceback", new ArrayList<>(traceback.subList(Math.max(0, total - 12), total)));
        info.put("frames_total", total);
        return info;
    }

    // ------------------------------------------------------------------ snapshots
    /** The state at one stop, already as JSON (several events of one stop share it). */
    static final class Snap {
        String frames;
        int out;
        int inp;
        int[] lines;
    }

    Map<String, Object> moduleLocals() {
        Map<String, Object> locals = new LinkedHashMap<>();
        for (Statics holder : statics) {
            Map<Field, Value> values = holder.type.getValues(holder.fields);
            for (Field field : holder.fields) {
                locals.put(holder.prefix + field.name(), serialize(values.get(field)));
            }
        }
        return locals;
    }

    /**
     * frames: the thread's stack (null: no traced frame can be read).  First everything is read
     * from the stopped frames, then it is turned into values - describing a value may run
     * toString() in the target, after which the frames are no longer valid.
     */
    Snap snapshot(List<StackFrame> frames) throws Exception {
        output.drain(false);
        int shown = frames == null ? 0 : stack.size();
        boolean full = shown + 1 <= FULL_STACK_DEPTH;
        int total = frames == null ? 0 : frames.size();
        int[] lines = new int[shown];
        ObjectReference[] self = new ObjectReference[shown];
        List<List<LocalVariable>> names = new ArrayList<>();
        List<Map<LocalVariable, Value>> values = new ArrayList<>();
        for (int i = 0; i < shown; i++) {
            Frame frame = stack.get(i);
            StackFrame live = frames.get(total - 1 - frame.depth);
            lines[i] = live.location().lineNumber();
            List<LocalVariable> visible = null;
            Map<LocalVariable, Value> read = null;
            if (full || i == shown - 1) {
                if (!frame.info.method.isStatic()) {
                    self[i] = live.thisObject();
                }
                try {
                    visible = live.visibleVariables();
                    read = live.getValues(visible);
                } catch (AbsentInformationException noNames) {
                    visible = List.of();
                    read = Map.of();
                }
            }
            names.add(visible);
            values.add(read);
        }

        List<Object> out = new ArrayList<>();
        Map<String, Object> module = new LinkedHashMap<>();
        module.put("id", 0);
        module.put("func", "<module>");
        module.put("line", entryLine());
        Map<String, Object> moduleLocals = moduleLocals();
        module.put("locals", moduleLocals);
        out.add(module);
        for (int i = 0; i < shown; i++) {
            Frame frame = stack.get(i);
            Map<String, Object> entry = new LinkedHashMap<>();
            entry.put("id", frame.id);
            entry.put("func", frame.info.func);
            entry.put("line", lines[i]);
            if (names.get(i) != null) {
                Map<String, Object> locals = new LinkedHashMap<>();
                if (!frame.info.method.isStatic()) {
                    locals.put("this", serialize(self[i]));
                }
                for (LocalVariable variable : names.get(i)) {
                    locals.put(variable.name(), serialize(values.get(i).get(variable)));
                }
                entry.put("locals", locals);
            }
            out.add(entry);
        }
        Snap snap = new Snap();
        snap.frames = Json.write(out);
        snap.out = output.size;
        snap.inp = nextInput;
        snap.lines = lines;
        lastModuleLocals = Json.write(moduleLocals);
        return snap;
    }

    static String stateJson(String frames, int out, int inp) {
        return "{\"frames\":" + frames + ",\"out\":" + out + ",\"inp\":" + inp + "}";
    }

    // ------------------------------------------------------------------ values
    enum Kind {
        OBJECT, BOX, ARRAY_LIST, VECTOR, DEQUE, LINKED_LIST, HEAP, AS_LIST, LIST_N, LIST_12,
        HASH_MAP, LINKED_MAP, TREE_MAP, HASH_SET, TREE_SET, ENUM, LAMBDA, BUILDER, THROWABLE,
        OPAQUE, TO_STRING, COLLECTION, OPTIONAL, ENTRY
    }

    /** How the instances of one class are shown, worked out once per class. */
    static final class TypeInfo {
        Kind kind = Kind.OPAQUE;
        String simple;
        String name;
        List<Field> fields = List.of();
        Field a;
        Field b;
        Field c;
        Method method;
        boolean set;
        boolean userThrowable;
        boolean plain;        // toString() stays inside the JDK whatever the object holds
    }

    /** The objects on the path from a variable down to the value being described. */
    static final class Seen {
        final int id;
        final Seen up;
        final int size;

        Seen(int id, Seen up) {
            this.id = id;
            this.up = up;
            this.size = up == null ? 1 : up.size + 1;
        }

        static boolean has(Seen seen, int id) {
            for (Seen s = seen; s != null; s = s.up) {
                if (s.id == id) {
                    return true;
                }
            }
            return false;
        }

        static int size(Seen seen) {
            return seen == null ? 0 : seen.size;
        }
    }

    static final Map<String, Kind> KNOWN = new HashMap<>();
    static final Map<Kind, String[]> PARTS = new HashMap<>();

    static {
        for (String box : new String[]{"Integer", "Long", "Short", "Byte", "Double", "Float", "Boolean", "Character"}) {
            KNOWN.put("java.lang." + box, Kind.BOX);
        }
        KNOWN.put("java.util.ArrayList", Kind.ARRAY_LIST);
        KNOWN.put("java.util.Vector", Kind.VECTOR);          // and so java.util.Stack
        KNOWN.put("java.util.ArrayDeque", Kind.DEQUE);
        KNOWN.put("java.util.LinkedList", Kind.LINKED_LIST);
        KNOWN.put("java.util.PriorityQueue", Kind.HEAP);
        KNOWN.put("java.util.Arrays$ArrayList", Kind.AS_LIST);
        KNOWN.put("java.util.ImmutableCollections$ListN", Kind.LIST_N);
        KNOWN.put("java.util.ImmutableCollections$List12", Kind.LIST_12);
        KNOWN.put("java.util.LinkedHashMap", Kind.LINKED_MAP);
        KNOWN.put("java.util.HashMap", Kind.HASH_MAP);
        KNOWN.put("java.util.TreeMap", Kind.TREE_MAP);
        KNOWN.put("java.util.HashSet", Kind.HASH_SET);       // and LinkedHashSet
        KNOWN.put("java.util.TreeSet", Kind.TREE_SET);
        KNOWN.put("java.lang.AbstractStringBuilder", Kind.BUILDER);
        KNOWN.put("java.util.Optional", Kind.OPTIONAL);
        PARTS.put(Kind.OPTIONAL, new String[]{"value"});
        PARTS.put(Kind.BOX, new String[]{"value"});
        PARTS.put(Kind.ARRAY_LIST, new String[]{"elementData", "size"});
        PARTS.put(Kind.VECTOR, new String[]{"elementData", "elementCount"});
        PARTS.put(Kind.DEQUE, new String[]{"elements", "head", "tail"});
        PARTS.put(Kind.LINKED_LIST, new String[]{"first", "size"});
        PARTS.put(Kind.HEAP, new String[]{"queue", "size"});
        PARTS.put(Kind.AS_LIST, new String[]{"a"});
        PARTS.put(Kind.LIST_N, new String[]{"elements"});
        PARTS.put(Kind.LIST_12, new String[]{"e0", "e1"});
        PARTS.put(Kind.LINKED_MAP, new String[]{"head", "size"});
        PARTS.put(Kind.HASH_MAP, new String[]{"table", "size"});
        PARTS.put(Kind.TREE_MAP, new String[]{"root", "size"});
        PARTS.put(Kind.HASH_SET, new String[]{"map"});
        PARTS.put(Kind.TREE_SET, new String[]{"m"});
        PARTS.put(Kind.BUILDER, new String[]{"value", "count", "coder"});
    }

    final Map<ReferenceType, TypeInfo> types = new HashMap<>();
    final Map<String, List<Field>> nodeFields = new HashMap<>();
    final Map<Long, Integer> ids = new HashMap<>();
    final List<ObjectReference> keep = new ArrayList<>();   // mirrors stay alive, so ids are never reused
    final Map<Long, Map<String, Object>> constants = new HashMap<>();   // strings, boxes, enum constants
    final Map<Long, Map<Field, Value>> fieldCache = new HashMap<>();    // valid during one stop
    final Map<Long, List<Value>> arrayCache = new HashMap<>();
    final Map<Long, String> texts = new HashMap<>();
    int budget;
    int invokes;
    boolean canInvoke;
    boolean learnerToString;   // a class of the program declares toString()

    int oid(ObjectReference object) {
        Long key = object.uniqueID();
        Integer id = ids.get(key);
        if (id == null) {
            id = ids.size() + 1;
            ids.put(key, id);
            keep.add(object);
        }
        return id;
    }

    /** One variable: a fresh budget of objects. */
    Map<String, Object> serialize(Value value) {
        budget = MAX_NODES;
        return describe(value, 0, null);
    }

    Map<String, Object> describe(Value value, int depth, Seen seen) {
        try {
            return describe0(value, depth, seen);
        } catch (VMDisconnectedException gone) {
            throw gone;
        } catch (RuntimeException unreadable) {   // a value must never break the trace
            String type = value == null ? "NoneType" : simpleName(value.type().name());
            return leaf(type, "<unreadable: " + unreadable.getClass().getSimpleName() + ">");
        }
    }

    static Map<String, Object> leaf(String type, String text) {
        Map<String, Object> value = new LinkedHashMap<>();
        value.put("t", type);
        value.put("r", text);
        return value;
    }

    Map<String, Object> describe0(Value value, int depth, Seen seen) {
        if (value == null) {
            return leaf("NoneType", "null");
        }
        if (value instanceof PrimitiveValue) {
            if (value instanceof BooleanValue) {
                return leaf("bool", ((BooleanValue) value).value() ? "true" : "false");
            }
            if (value instanceof CharValue) {
                return leaf("char", charText(((CharValue) value).value()));
            }
            if (value instanceof FloatValue) {
                return leaf("float", Float.toString(((FloatValue) value).value()));
            }
            if (value instanceof DoubleValue) {
                return leaf("float", Double.toString(((DoubleValue) value).value()));
            }
            return leaf("int", Long.toString(((PrimitiveValue) value).longValue()));   // byte short int long
        }
        if (value instanceof VoidValue) {
            return leaf("void", "void");
        }
        if (value instanceof StringReference) {
            Long key = ((StringReference) value).uniqueID();
            Map<String, Object> known = constants.get(key);
            if (known == null) {
                String text = ((StringReference) value).value();
                known = leaf("str", shorten(quoteText(text), MAX_REPR));
                known.put("len", text.codePointCount(0, text.length()));
                constants.put(key, known);
                keep.add((ObjectReference) value);
            }
            return known;
        }
        if (value instanceof ArrayReference) {
            ArrayReference array = (ArrayReference) value;
            int id = oid(array);
            int length = array.length();
            return sequence("list", id, length, depth, seen, () -> arrayItems(array, id, length));
        }
        if (value instanceof ClassObjectReference) {
            return leaf("Class", simpleName(((ClassObjectReference) value).reflectedType().name()));
        }
        ObjectReference object = (ObjectReference) value;
        TypeInfo info = typeInfo(object.referenceType());
        switch (info.kind) {
            case OBJECT:
                return object(object, info, seen);
            case BOX:
            case ENUM: {
                Long key = object.uniqueID();
                Map<String, Object> known = constants.get(key);
                if (known == null) {
                    Value inner = object.getValue(info.a);
                    if (info.kind == Kind.ENUM && !(inner instanceof StringReference)) {
                        return leaf(info.simple, "<" + info.simple + ">");   // still being constructed
                    }
                    known = info.kind == Kind.BOX ? describe0(inner, depth, seen)
                            : leaf(info.simple, ((StringReference) inner).value());
                    constants.put(key, known);
                    keep.add(object);
                }
                return known;
            }
            case ARRAY_LIST: case VECTOR: case DEQUE: case LINKED_LIST: case HEAP:
            case AS_LIST: case LIST_N: case LIST_12: {
                int id = oid(object);
                Listing listing = listing(object, info);
                return sequence("list", id, listing.size, depth, seen, () -> listing.items);
            }
            case HASH_MAP: case LINKED_MAP: case TREE_MAP: {
                int id = oid(object);
                return mapping(id, entries(object, info), depth, seen);
            }
            case HASH_SET: case TREE_SET: {
                int id = oid(object);
                Value backing = fields(object, info.fields).get(info.a);
                TypeInfo inner = backing instanceof ObjectReference
                        ? typeInfo(((ObjectReference) backing).referenceType()) : null;
                if (inner == null || !(inner.kind == Kind.HASH_MAP || inner.kind == Kind.LINKED_MAP
                        || inner.kind == Kind.TREE_MAP)) {
                    return leaf(info.simple, textOf(object, info));
                }
                Entries found = entries((ObjectReference) backing, inner);
                List<Value> keys = new ArrayList<>();
                for (Value[] pair : found.pairs) {
                    keys.add(pair[0]);
                }
                return sequence("set", id, found.size, depth, seen, () -> keys);
            }
            case COLLECTION: {
                Value copy = invoke(object, info.method);   // toArray()
                if (copy instanceof ArrayReference) {
                    ArrayReference array = (ArrayReference) copy;
                    int length = array.length();
                    List<Value> items = length == 0 ? List.of() : array.getValues(0, Math.min(length, MAX_ITEMS));
                    return sequence(info.set ? "set" : "list", oid(object), length, depth, seen, () -> items);
                }
                return leaf(info.simple, "<" + info.simple + ">");
            }
            case LAMBDA:
                return leaf("function", "<lambda>");
            case BUILDER:
                return leaf(info.simple, shorten(builderText(object, info), MAX_REPR));
            case THROWABLE: {
                Value message = object.getValue(info.a);
                String text = info.name + (message instanceof StringReference
                        ? ": " + ((StringReference) message).value() : "");
                return leaf(info.simple, shorten(text, MAX_REPR));
            }
            case OPTIONAL: {
                Value held = fields(object, info.fields).get(info.a);
                String text = held == null ? "Optional.empty"
                        : "Optional[" + describe(held, depth + 1, seen).get("r") + "]";
                return leaf(info.simple, shorten(text, MAX_REPR));
            }
            case ENTRY: {
                Map<Field, Value> read = fields(object, info.fields);
                String text = describe(read.get(info.a), depth + 1, seen).get("r") + "="
                        + describe(read.get(info.b), depth + 1, seen).get("r");
                return leaf(info.simple, shorten(text, MAX_REPR));
            }
            case TO_STRING:
                return leaf(info.simple, shorten(textOf(object, info), MAX_REPR));
            default:
                return leaf(info.simple, "<" + info.simple + ">");
        }
    }

    interface Items {
        List<Value> get();
    }

    static Map<String, Object> stub(String type, int id, int size, String text, boolean cut) {
        Map<String, Object> value = new LinkedHashMap<>();
        value.put("t", type);
        value.put("id", id);
        value.put("len", size);
        value.put("ref", true);
        value.put("r", text);
        if (cut) {
            value.put("cut", true);   // left out because of a size limit, not because it repeats
        }
        return value;
    }

    Map<String, Object> sequence(String type, int id, int size, int depth, Seen seen, Items source) {
        boolean repeats = Seen.has(seen, id);
        if (depth >= MAX_DEPTH || repeats || budget <= 0) {
            return stub(type, id, size, "[...]", !repeats);
        }
        budget--;
        Seen inner = new Seen(id, seen);
        List<Object> items = new ArrayList<>();
        StringBuilder body = new StringBuilder();
        for (Value item : source.get()) {
            Map<String, Object> one = describe(item, depth + 1, inner);
            items.add(one);
            if (body.length() <= MAX_REPR) {
                body.append(items.size() > 1 ? ", " : "").append(one.get("r"));
            }
        }
        if (size > items.size()) {
            body.append(", …");
        }
        String text = type.equals("set") ? (size == 0 ? "set()" : "{" + body + "}") : "[" + body + "]";
        Map<String, Object> value = new LinkedHashMap<>();
        value.put("t", type);
        value.put("id", id);
        value.put("len", size);
        value.put("items", items);
        value.put("r", shorten(text, MAX_REPR));
        return value;
    }

    Map<String, Object> mapping(int id, Entries found, int depth, Seen seen) {
        boolean repeats = Seen.has(seen, id);
        if (depth >= MAX_DEPTH || repeats || budget <= 0) {
            return stub("dict", id, found.size, "{...}", !repeats);
        }
        budget--;
        Seen inner = new Seen(id, seen);
        List<Object> entries = new ArrayList<>();
        StringBuilder body = new StringBuilder();
        for (Value[] pair : found.pairs) {
            Map<String, Object> key = describe(pair[0], depth + 1, inner);
            Map<String, Object> val = describe(pair[1], depth + 1, inner);
            entries.add(List.of(key, val));
            if (body.length() <= MAX_REPR) {
                body.append(entries.size() > 1 ? ", " : "").append(key.get("r")).append(": ").append(val.get("r"));
            }
        }
        if (found.size > entries.size()) {
            body.append(", …");
        }
        Map<String, Object> value = new LinkedHashMap<>();
        value.put("t", "dict");
        value.put("id", id);
        value.put("len", found.size);
        value.put("entries", entries);
        value.put("r", shorten("{" + body + "}", MAX_REPR));
        return value;
    }

    /** An instance of one of the learner's classes: its fields, followed through other objects. */
    Map<String, Object> object(ObjectReference object, TypeInfo info, Seen seen) {
        int id = oid(object);
        boolean repeats = Seen.has(seen, id);
        if (Seen.size(seen) >= MAX_CHAIN || repeats || budget <= 0) {
            Map<String, Object> value = new LinkedHashMap<>();
            value.put("t", "object");
            value.put("cls", info.simple);
            value.put("id", id);
            value.put("ref", true);
            value.put("r", "<" + info.simple + ">");
            if (!repeats) {
                value.put("cut", true);
            }
            return value;
        }
        budget--;
        Seen inner = new Seen(id, seen);
        Map<Field, Value> read = fields(object, info.fields);
        Map<String, Object> attrs = new LinkedHashMap<>();
        StringBuilder body = new StringBuilder();
        for (Field field : info.fields) {
            if (attrs.size() >= MAX_ITEMS) {
                break;
            }
            String name = info.userThrowable && field == info.a ? "message" : field.name();
            Map<String, Object> one = describe(read.get(field), 0, inner);   // nesting is counted per object
            attrs.put(name, one);
            if (body.length() <= MAX_REPR) {
                body.append(attrs.size() > 1 ? ", " : "").append(name).append('=').append(brief(one));
            }
        }
        Map<String, Object> value = new LinkedHashMap<>();
        value.put("t", "object");
        value.put("cls", info.simple);
        value.put("id", id);
        value.put("attrs", attrs);
        value.put("r", shorten(info.simple + "(" + body + ")", MAX_REPR));
        return value;
    }

    /** Text of an attribute: an object held by another object is written as Node(…). */
    @SuppressWarnings("unchecked")
    static String brief(Map<String, Object> value) {
        if ("object".equals(value.get("t")) && value.containsKey("attrs")) {
            return value.get("cls") + "(…)";
        }
        Object items = value.get("items");
        if ("list".equals(value.get("t")) && items instanceof List && !((List<Object>) items).isEmpty()) {
            List<Object> list = (List<Object>) items;
            boolean objects = false;
            for (Object item : list) {
                objects |= "object".equals(((Map<String, Object>) item).get("t"));
            }
            if (objects) {
                StringBuilder inner = new StringBuilder();
                for (int i = 0; i < list.size() && i < 6; i++) {
                    inner.append(i > 0 ? ", " : "").append(brief((Map<String, Object>) list.get(i)));
                }
                return "[" + inner + (list.size() > 6 ? ", …" : "") + "]";
            }
        }
        return (String) value.get("r");
    }

    TypeInfo typeInfo(ReferenceType type) {
        TypeInfo info = types.get(type);
        if (info == null) {
            info = new TypeInfo();
            info.name = type.name();
            info.simple = simpleName(info.name);
            try {
                classify(type, info);
            } catch (VMDisconnectedException gone) {
                throw gone;
            } catch (RuntimeException unknown) {
                info.kind = Kind.OPAQUE;
            }
            types.put(type, info);
        }
        return info;
    }

    void classify(ReferenceType type, TypeInfo info) {
        if (info.name.contains("$$Lambda") || !(type instanceof ClassType)) {
            info.kind = Kind.LAMBDA;
            return;
        }
        List<ClassType> chain = new ArrayList<>();
        for (ClassType c = (ClassType) type; c != null; c = c.superclass()) {
            chain.add(c);
        }
        boolean user = userNames.contains(info.name);
        boolean throwable = false;
        for (int i = 0; i < chain.size(); i++) {
            String name = chain.get(i).name();
            if (name.equals("java.lang.Enum")) {
                info.kind = Kind.ENUM;
                info.simple = simpleName(chain.get(Math.max(i - 1, 0)).name());
                info.a = chain.get(i).fieldByName("name");
                return;
            }
            throwable |= name.equals("java.lang.Throwable");
        }
        for (int i = 0; i < chain.size(); i++) {
            Kind kind = KNOWN.get(chain.get(i).name());
            if (kind == null) {
                continue;
            }
            String[] wanted = PARTS.get(kind);
            List<Field> found = new ArrayList<>();
            for (String name : wanted) {
                Field field = null;
                for (int j = i; j < chain.size() && field == null; j++) {
                    for (Field declared : chain.get(j).fields()) {
                        if (declared.name().equals(name) && !declared.isStatic()) {
                            field = declared;
                        }
                    }
                }
                if (field != null) {
                    found.add(field);
                }
            }
            if (found.size() == wanted.length) {
                info.kind = kind;
                info.fields = found;
                info.a = found.get(0);
                info.b = found.size() > 1 ? found.get(1) : null;
                info.c = found.size() > 2 ? found.get(2) : null;
                return;
            }
            break;   // a JDK whose internals look different: fall back to toString()
        }
        Field message = throwable ? vm.classesByName("java.lang.Throwable").get(0).fieldByName("detailMessage") : null;
        if (user) {
            info.kind = Kind.OBJECT;
            List<Field> own = new ArrayList<>();
            if (message != null) {
                own.add(message);
                info.a = message;
                info.userThrowable = true;
            }
            for (int i = chain.size() - 1; i >= 0; i--) {   // inherited fields first
                if (userNames.contains(chain.get(i).name())) {
                    for (Field field : chain.get(i).fields()) {
                        if (!field.isStatic() && !field.isSynthetic()) {
                            own.add(field);
                        }
                    }
                }
            }
            info.fields = own;
            return;
        }
        if (message != null) {
            info.kind = Kind.THROWABLE;
            info.a = message;
            return;
        }
        ClassType cls = (ClassType) type;
        if (info.name.equals("java.util.Scanner") || info.name.startsWith("java.io.")) {
            info.kind = Kind.OPAQUE;   // their toString() is noise that changes with every read
            return;
        }
        boolean collection = false;
        boolean entry = false;
        for (InterfaceType implemented : cls.allInterfaces()) {
            collection |= implemented.name().equals("java.util.Collection");
            info.set |= implemented.name().equals("java.util.Set");
            entry |= implemented.name().equals("java.util.Map$Entry");
        }
        if (entry) {   // what a loop over map.entrySet() hands out
            List<Field> parts = nodeParts(type, "key", "value");
            if (parts != null) {
                info.kind = Kind.ENTRY;
                info.simple = "Entry";
                info.fields = parts;
                info.a = parts.get(0);
                info.b = parts.get(1);
                return;
            }
        }
        if (collection) {
            info.method = cls.concreteMethodByName("toArray", "()[Ljava/lang/Object;");
            if (info.method != null) {
                info.kind = Kind.COLLECTION;
                return;
            }
        }
        Method text = cls.concreteMethodByName("toString", "()Ljava/lang/String;");
        if (text != null && !text.declaringType().name().equals("java.lang.Object")) {
            info.kind = Kind.TO_STRING;
            info.method = text;
            for (String prefix : PLAIN_VALUES) {
                info.plain |= info.name.startsWith(prefix);
            }
        }
    }

    /** JDK classes whose toString() cannot end up in the learner's own code. */
    static final String[] PLAIN_VALUES = {"java.lang.", "java.math.", "java.time.", "java.text.", "java.net.",
        "java.nio.", "sun.nio.", "java.util.concurrent.atomic.", "java.util.UUID", "java.util.Date",
        "java.util.Locale", "java.util.Currency", "java.util.BitSet", "java.util.StringJoiner",
        "java.util.regex."};

    Map<Field, Value> fields(ObjectReference object, List<Field> wanted) {
        Long key = object.uniqueID();
        Map<Field, Value> read = fieldCache.get(key);
        if (read == null) {
            read = wanted.isEmpty() ? Map.of() : object.getValues(wanted);
            fieldCache.put(key, read);
        }
        return read;
    }

    List<Value> arrayItems(ArrayReference array, int id, int length) {
        Long key = array.uniqueID();
        List<Value> items = arrayCache.get(key);
        if (items == null) {
            items = length == 0 ? List.of() : array.getValues(0, Math.min(length, MAX_ITEMS));
            arrayCache.put(key, items);
        }
        return items;
    }

    static int intOf(Value value) {
        return value instanceof PrimitiveValue ? ((PrimitiveValue) value).intValue() : 0;
    }

    static final class Listing {
        int size;
        List<Value> items = List.of();
    }

    static List<Value> slice(Value array, int from, int count) {
        if (!(array instanceof ArrayReference) || count <= 0) {
            return List.of();
        }
        ArrayReference a = (ArrayReference) array;
        int length = a.length();
        if (from >= length) {
            return List.of();
        }
        return a.getValues(from, Math.min(Math.min(count, MAX_ITEMS), length - from));
    }

    /** The elements of a list-like JDK collection, read from its fields (no code runs in the target). */
    Listing listing(ObjectReference object, TypeInfo info) {
        Listing out = new Listing();
        Map<Field, Value> read = fields(object, info.fields);
        switch (info.kind) {
            case ARRAY_LIST: case VECTOR: case HEAP:
                out.size = intOf(read.get(info.b));
                out.items = slice(read.get(info.a), 0, out.size);
                break;
            case AS_LIST: case LIST_N: {
                Value array = read.get(info.a);
                out.size = array instanceof ArrayReference ? ((ArrayReference) array).length() : 0;
                out.items = slice(array, 0, out.size);
                break;
            }
            case LIST_12: {
                List<Value> items = new ArrayList<>();
                items.add(read.get(info.a));
                Value second = read.get(info.b);   // a plain Object marks "no second element"
                if (second == null || !((ObjectReference) second).referenceType().name().equals("java.lang.Object")) {
                    items.add(second);
                }
                out.size = items.size();
                out.items = items;
                break;
            }
            case DEQUE: {
                Value array = read.get(info.a);
                int length = array instanceof ArrayReference ? ((ArrayReference) array).length() : 0;
                int head = intOf(read.get(info.b));
                int tail = intOf(read.get(info.c));
                out.size = length == 0 ? 0 : ((tail - head) % length + length) % length;
                int wanted = Math.min(out.size, MAX_ITEMS);
                List<Value> items = new ArrayList<>(slice(array, head, wanted));
                if (items.size() < wanted) {
                    items.addAll(slice(array, 0, wanted - items.size()));   // wrapped around the end
                }
                out.items = items;
                break;
            }
            case LINKED_LIST: {
                out.size = intOf(read.get(info.b));
                List<Value> items = new ArrayList<>();
                Value node = read.get(info.a);
                while (node instanceof ObjectReference && items.size() < MAX_ITEMS) {
                    ObjectReference n = (ObjectReference) node;
                    List<Field> parts = nodeParts(n.referenceType(), "item", "next");
                    if (parts == null) {
                        break;
                    }
                    Map<Field, Value> values = fields(n, parts);
                    items.add(values.get(parts.get(0)));
                    node = values.get(parts.get(1));
                }
                out.items = items;
                break;
            }
            default:
                break;
        }
        return out;
    }

    static final class Entries {
        int size;
        final List<Value[]> pairs = new ArrayList<>();
    }

    List<Field> nodeParts(ReferenceType type, String... names) {
        String key = type.name() + "|" + String.join(",", names);
        if (nodeFields.containsKey(key)) {
            return nodeFields.get(key);
        }
        List<Field> found = new ArrayList<>();
        List<Field> all = type.allFields();
        for (String name : names) {
            for (Field field : all) {
                if (field.name().equals(name) && !field.isStatic()) {
                    found.add(field);
                    break;
                }
            }
        }
        List<Field> result = found.size() == names.length ? found : null;
        nodeFields.put(key, result);
        return result;
    }

    /** The entries of a HashMap / LinkedHashMap / TreeMap in iteration order, read from its fields. */
    Entries entries(ObjectReference map, TypeInfo info) {
        Entries out = new Entries();
        Map<Field, Value> read = fields(map, info.fields);
        out.size = intOf(read.get(info.b));
        Value start = read.get(info.a);
        if (out.size == 0 || start == null) {
            return out;
        }
        if (info.kind == Kind.HASH_MAP) {
            ArrayReference table = (ArrayReference) start;
            for (Value bucket : table.getValues()) {
                Value node = bucket;
                while (node instanceof ObjectReference && out.pairs.size() < MAX_ITEMS) {
                    ObjectReference n = (ObjectReference) node;
                    List<Field> parts = nodeParts(n.referenceType(), "key", "value", "next");
                    if (parts == null) {
                        return out;
                    }
                    Map<Field, Value> values = fields(n, parts);
                    out.pairs.add(new Value[]{values.get(parts.get(0)), values.get(parts.get(1))});
                    node = values.get(parts.get(2));
                }
                if (out.pairs.size() >= MAX_ITEMS) {
                    break;
                }
            }
        } else if (info.kind == Kind.LINKED_MAP) {
            Value node = start;
            while (node instanceof ObjectReference && out.pairs.size() < MAX_ITEMS) {
                ObjectReference n = (ObjectReference) node;
                List<Field> parts = nodeParts(n.referenceType(), "key", "value", "after");
                if (parts == null) {
                    return out;
                }
                Map<Field, Value> values = fields(n, parts);
                out.pairs.add(new Value[]{values.get(parts.get(0)), values.get(parts.get(1))});
                node = values.get(parts.get(2));
            }
        } else {   // TreeMap: smallest key first
            ArrayDeque<Map<Field, Value>> path = new ArrayDeque<>();
            ArrayDeque<List<Field>> pathParts = new ArrayDeque<>();
            Value node = start;
            while ((node instanceof ObjectReference || !path.isEmpty()) && out.pairs.size() < MAX_ITEMS) {
                while (node instanceof ObjectReference) {
                    ObjectReference n = (ObjectReference) node;
                    List<Field> parts = nodeParts(n.referenceType(), "key", "value", "left", "right");
                    if (parts == null) {
                        return out;
                    }
                    Map<Field, Value> values = fields(n, parts);
                    path.push(values);
                    pathParts.push(parts);
                    node = values.get(parts.get(2));
                }
                Map<Field, Value> values = path.pop();
                List<Field> parts = pathParts.pop();
                out.pairs.add(new Value[]{values.get(parts.get(0)), values.get(parts.get(1))});
                node = values.get(parts.get(3));
            }
        }
        return out;
    }

    /** The text of a StringBuilder, read straight from its bytes. */
    String builderText(ObjectReference builder, TypeInfo info) {
        Map<Field, Value> read = fields(builder, info.fields);
        int count = intOf(read.get(info.b));
        int coder = intOf(read.get(info.c));   // 0: one byte per character, 1: two
        int shown = Math.min(count, MAX_REPR + 8);
        List<Value> raw = slice0((ArrayReference) read.get(info.a), shown << coder);
        byte[] data = new byte[raw.size()];
        for (int i = 0; i < data.length; i++) {
            data[i] = ((ByteValue) raw.get(i)).value();
        }
        String text = coder == 0 ? new String(data, StandardCharsets.ISO_8859_1)
                : new String(data, java.nio.ByteOrder.nativeOrder() == java.nio.ByteOrder.BIG_ENDIAN
                        ? StandardCharsets.UTF_16BE : StandardCharsets.UTF_16LE);
        return count > shown ? text + "…" : text;
    }

    static List<Value> slice0(ArrayReference array, int count) {
        if (array == null || count <= 0) {
            return List.of();
        }
        return array.getValues(0, Math.min(count, array.length()));
    }

    /**
     * toString() of a JDK object, run in the target; the last known text when that is not possible
     * right now.  Once the learner's program has a toString() of its own, only classes that cannot
     * lead into it are asked: describing a value must not run (and print from) the learner's code.
     */
    String textOf(ObjectReference object, TypeInfo info) {
        if (info.method == null || (learnerToString && !info.plain)) {
            return "<" + info.simple + ">";
        }
        Long key = object.uniqueID();
        Value text = invoke(object, info.method);
        if (text instanceof StringReference) {
            String value = ((StringReference) text).value();
            texts.put(key, value);
            oid(object);   // keeps the mirror, so the key stays this object's
            return value;
        }
        String before = texts.get(key);
        return before != null ? before : "<" + info.simple + ">";
    }

    /**
     * Runs a method of a JDK object in the stopped thread.  Whatever happens meanwhile in the
     * target (an exception inside the JDK, a breakpoint in the learner's code reached through a
     * callback) would stop the thread for good, so a helper lets those events pass.
     */
    Value invoke(ObjectReference target, Method method) {
        if (!canInvoke || method == null || invokes >= MAX_INVOKES) {
            return null;
        }
        invokes++;
        Thread pump = new Thread(() -> {
            try {
                while (true) {
                    queue.remove().resume();
                }
            } catch (InterruptedException | RuntimeException done) {
                // the call is over (or the target is gone)
            }
        }, "invoke");
        pump.setDaemon(true);
        pump.start();
        try {
            return target.invokeMethod(mainThread, method, List.of(), ObjectReference.INVOKE_SINGLE_THREADED);
        } catch (VMDisconnectedException gone) {
            throw gone;
        } catch (Exception failed) {
            return null;
        } finally {
            pump.interrupt();
            try {
                pump.join();
            } catch (InterruptedException ignored) {
                Thread.currentThread().interrupt();
            }
        }
    }

    // ------------------------------------------------------------------ text helpers
    static String shorten(String text, int limit) {
        return text.length() <= limit ? text : text.substring(0, limit - 1) + "…";
    }

    /** A string the way Python's repr() writes it, so both languages look the same. */
    static String quoteText(String text) {
        int limit = Math.min(text.length(), MAX_REPR + 8);
        boolean single = text.indexOf('\'') >= 0;
        boolean dbl = text.indexOf('"') >= 0;
        char quote = single && !dbl ? '"' : '\'';
        StringBuilder out = new StringBuilder(limit + 8).append(quote);
        for (int i = 0; i < limit; i++) {
            char c = text.charAt(i);
            if (c == quote || c == '\\') {
                out.append('\\').append(c);
            } else if (c == '\n') {
                out.append("\\n");
            } else if (c == '\r') {
                out.append("\\r");
            } else if (c == '\t') {
                out.append("\\t");
            } else if (c < 0x20 || c == 0x7f) {
                out.append(String.format("\\x%02x", (int) c));
            } else {
                out.append(c);
            }
        }
        if (limit < text.length()) {
            return out.append('…').toString();
        }
        return out.append(quote).toString();
    }

    static String charText(char c) {
        switch (c) {
            case '\'': return "'\\''";
            case '\\': return "'\\\\'";
            case '\n': return "'\\n'";
            case '\r': return "'\\r'";
            case '\t': return "'\\t'";
            default:
                return c < 0x20 || c == 0x7f || Character.isSurrogate(c)
                        ? String.format("'\\u%04x'", (int) c) : "'" + c + "'";
        }
    }

    // ------------------------------------------------------------------ results
    void conclude() throws Exception {
        int exit = -1;
        if (status == null && !timedOut && process.waitFor(5, TimeUnit.SECONDS)) {
            exit = process.exitValue();
        }
        killTarget();
        output.drain(true);
        if (status == null) {
            if (timedOut) {
                status = "timeout";
            } else if (pendingError != null && exit != 0) {
                status = "error";
                error = pendingError;
            } else if (!sawDeath && exit != 0) {
                status = "error";
                String[] printed = output.text.toString().strip().split("\n");
                error = errorInfo("RuntimeError", printed[printed.length - 1].isBlank()
                        ? "The Java program ended unexpectedly." : printed[printed.length - 1].strip(),
                        null, new ArrayList<>());
            } else {
                status = "ok";
            }
            if (!status.equals("timeout")) {
                String locals = finalModuleLocals != null ? finalModuleLocals : lastModuleLocals;
                finalJson = stateJson("[" + moduleFrame(entryLine(), locals) + "]", output.size, nextInput);
            }
        }
        write();
    }

    /** The tracer itself failed: say so instead of leaving no result. */
    void giveUp(Throwable problem) {
        synchronized (lock) {
            if (written) {
                return;
            }
            status = "unavailable";
            dropEvents = true;
            finalJson = null;
            waiting = null;
            error = errorInfo("TracerError", "The Java tracer failed: " + problem, null, new ArrayList<>());
            try {
                write();
            } catch (IOException | RuntimeException ignored) {
                // java_trace.py reports the missing result
            }
        }
    }

    void write() throws IOException {
        synchronized (lock) {
            if (written) {
                return;
            }
            written = true;
            if (eventSink != null) {
                eventSink.close();
            }
            StringBuilder json = new StringBuilder(1 << 16);
            json.append("],\"final\":").append(finalJson == null ? "null" : finalJson);
            json.append(",\"stdout\":").append(Json.quote(output == null ? "" : output.text.toString()));
            json.append(",\"output_truncated\":").append(output != null && output.truncated);
            json.append(",\"error\":").append(Json.write(error));
            if (diagnostics != null) {
                json.append(",\"diagnostics\":").append(Json.write(diagnostics));
            }
            json.append(",\"inputs_used\":").append(Json.write(new ArrayList<Object>(inputsUsed)));
            json.append(",\"inputs_given\":").append(stdinLines.size());
            json.append(",\"input_spans\":").append(Json.write(inputSpans));
            json.append(",\"waiting\":").append(Json.write(waiting));
            json.append(",\"duration_ms\":").append(Math.round((System.nanoTime() - started) / 1e5) / 10.0);
            json.append(",\"timing\":{\"compile_ms\":").append(Math.round(compileMs))
                    .append(",\"launch_ms\":").append(Math.round(launchMs)).append("}}");
            Path partial = resultPath.resolveSibling(resultPath.getFileName() + ".tmp");
            try (OutputStream out = Files.newOutputStream(partial)) {
                out.write(("{\"status\":" + Json.quote(status) + ",\"events\":[").getBytes(StandardCharsets.UTF_8));
                if (eventSink != null && !dropEvents) {
                    Files.copy(eventsPath(), out);
                }
                out.write(json.toString().getBytes(StandardCharsets.UTF_8));
            }
            Files.move(partial, resultPath, StandardCopyOption.REPLACE_EXISTING);
        }
    }

    Path eventsPath() {
        return workDir.resolve("events.part");
    }

    void addEvent(String event) {
        synchronized (lock) {
            if (written) {
                return;
            }
            try {
                if (eventSink == null) {
                    eventSink = Files.newBufferedWriter(eventsPath(), StandardCharsets.UTF_8);
                }
                if (eventCount > 0) {
                    eventSink.write(',');
                }
                eventSink.write(event);
                eventCount++;
            } catch (IOException failed) {
                throw new UncheckedIOException(failed);
            }
        }
    }

    /** A minimal JSON writer for maps, lists, strings, numbers, booleans and null. */
    static final class Json {
        static String write(Object value) {
            StringBuilder out = new StringBuilder();
            write(value, out);
            return out.toString();
        }

        @SuppressWarnings("unchecked")
        static void write(Object value, StringBuilder out) {
            if (value == null) {
                out.append("null");
            } else if (value instanceof String) {
                quote((String) value, out);
            } else if (value instanceof Map) {
                out.append('{');
                boolean first = true;
                for (Map.Entry<String, Object> entry : ((Map<String, Object>) value).entrySet()) {
                    if (!first) {
                        out.append(',');
                    }
                    first = false;
                    quote(entry.getKey(), out);
                    out.append(':');
                    write(entry.getValue(), out);
                }
                out.append('}');
            } else if (value instanceof List) {
                out.append('[');
                boolean first = true;
                for (Object item : (List<Object>) value) {
                    if (!first) {
                        out.append(',');
                    }
                    first = false;
                    write(item, out);
                }
                out.append(']');
            } else {
                out.append(value);   // Integer, Boolean
            }
        }

        static String quote(String text) {
            StringBuilder out = new StringBuilder(text.length() + 2);
            quote(text, out);
            return out.toString();
        }

        static void quote(String text, StringBuilder out) {
            out.append('"');
            int length = text.length();
            for (int i = 0; i < length; i++) {
                char c = text.charAt(i);
                if (c == '"' || c == '\\') {
                    out.append('\\').append(c);
                } else if (c == '\n') {
                    out.append("\\n");
                } else if (c == '\r') {
                    out.append("\\r");
                } else if (c == '\t') {
                    out.append("\\t");
                } else if (c < 0x20) {
                    out.append(String.format("\\u%04x", (int) c));
                } else if (Character.isHighSurrogate(c) && i + 1 < length && Character.isLowSurrogate(text.charAt(i + 1))) {
                    out.append(c).append(text.charAt(++i));
                } else if (Character.isSurrogate(c)) {
                    out.append('�');   // half a character cannot be written as UTF-8
                } else {
                    out.append(c);
                }
            }
            out.append('"');
        }
    }
}
