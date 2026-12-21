"""Error Analysis - plain-language knowledge about Python errors.

Each entry answers the three questions a learner has when a program fails:
what does this error mean, what usually causes it, and which concept to revise.
"""
from __future__ import annotations

ERROR_KNOWLEDGE: dict[str, dict[str, str]] = {
    "ZeroDivisionError": {
        "category": "arithmetic",
        "meaning": "The program tried to divide (or take a remainder) by zero, which is undefined.",
        "causes": "A divisor variable that is 0, a loop counter that starts at 0, or the length of an empty list.",
        "concept": "Guard divisions: check the divisor before dividing.",
    },
    "IndexError": {
        "category": "indexing",
        "meaning": "The program used a position that does not exist in the sequence.",
        "causes": "Off-by-one loop bounds (valid indexes run from 0 to len-1), or indexing an empty list.",
        "concept": "A list of length n has indexes 0 … n-1; range(len(x)) already stops at the last one.",
    },
    "KeyError": {
        "category": "lookup",
        "meaning": "The program looked up a dictionary key that is not in the dictionary.",
        "causes": "Reading a key before it was ever stored, or a typo / different capitalisation in the key.",
        "concept": "Use `key in d` or `d.get(key, default)` when a key may be missing.",
    },
    "NameError": {
        "category": "names",
        "meaning": "The program used a name that Python has never seen being created.",
        "causes": "A misspelt variable, using a variable before assigning it, or forgetting quotes around text.",
        "concept": "A variable only exists after an assignment to it has executed.",
    },
    "UnboundLocalError": {
        "category": "scope",
        "meaning": "A function read a local variable before giving it a value.",
        "causes": "Assigning to a name inside a function makes it local, hiding the global variable of the same name.",
        "concept": "Declare `global name` (or pass the value as a parameter) to change an outer variable.",
    },
    "TypeError": {
        "category": "types",
        "meaning": "An operation was applied to a value of the wrong type.",
        "causes": "Mixing text and numbers (input() always returns text), calling something that is not a function, or passing the wrong number of arguments.",
        "concept": "Convert explicitly with int(), float() or str() before combining values.",
    },
    "ValueError": {
        "category": "values",
        "meaning": "A function received a value of the right type but with unacceptable content.",
        "causes": "int('abc'), removing an item that is not in a list, unpacking the wrong number of values.",
        "concept": "Validate input before converting it, or handle the failure with try/except.",
    },
    "AttributeError": {
        "category": "attributes",
        "meaning": "The value does not have the attribute or method that was requested.",
        "causes": "A misspelt method name, a method from another language (push, length), or a variable that is unexpectedly None.",
        "concept": "In-place methods such as list.sort() and list.append() return None.",
    },
    "RecursionError": {
        "category": "recursion",
        "meaning": "A function kept calling itself until the call stack was full.",
        "causes": "A missing base case, or a recursive call whose argument never moves towards the base case.",
        "concept": "Every recursive function needs a base case and each call must make progress towards it.",
    },
    "SyntaxError": {
        "category": "syntax",
        "meaning": "Python could not understand the structure of the code, so nothing was executed.",
        "causes": "A missing colon, unbalanced brackets or quotes, or `=` used where `==` was meant.",
        "concept": "Block headers (if, for, while, def, class) end with a colon; brackets and quotes come in pairs.",
    },
    "IndentationError": {
        "category": "syntax",
        "meaning": "The indentation of the code does not form valid blocks.",
        "causes": "A block header with no indented body, or lines of one block indented by different amounts.",
        "concept": "Indentation is how Python knows which statements belong to a block.",
    },
    "EOFError": {
        "category": "input",
        "meaning": "The program asked for input, but there was nothing left to read.",
        "causes": "More input() calls than input lines provided.",
        "concept": "Supply one input line for every input() the program executes.",
    },
    "ImportError": {
        "category": "imports",
        "meaning": "The requested module could not be imported.",
        "causes": "A misspelt module name, or a package that is not installed on this computer "
                  "(install it from a terminal with `pip install <name>`).",
        "concept": "Only standard, safe modules (math, random, collections, …) are available here.",
    },
    "StopIteration": {
        "category": "iteration",
        "meaning": "next() was called on an iterator that has no more items.",
        "causes": "Calling next() more times than there are items.",
        "concept": "Use a for-loop, or give next() a default value.",
    },
    "OverflowError": {
        "category": "arithmetic",
        "meaning": "A number became too large to be represented.",
        "causes": "A float calculation that grows without bound.",
        "concept": "Check the growth of values inside loops.",
    },
    "AssertionError": {
        "category": "assertion",
        "meaning": "An assert statement checked a condition that turned out to be False.",
        "causes": "The program state differs from what the assert expected.",
        "concept": "Inspect the variables right before the assert.",
    },
}
ERROR_KNOWLEDGE["ModuleNotFoundError"] = ERROR_KNOWLEDGE["ImportError"]
ERROR_KNOWLEDGE["TabError"] = ERROR_KNOWLEDGE["IndentationError"]

ERROR_KNOWLEDGE.update({
    # ---- C and C++: the operating system stops the program instead of raising an exception
    "SegmentationFault": {
        "category": "memory",
        "meaning": "The program read or wrote memory that does not belong to it, so the operating system stopped it.",
        "causes": "Following a NULL pointer (`p->x` when p is NULL), using a pointer that was never set, an index far "
                  "outside an array, or using memory after free().",
        "concept": "Check a pointer before following it, and keep every index between 0 and size-1.",
    },
    "DivisionByZero": {
        "category": "arithmetic",
        "meaning": "The program divided a whole number (or took a remainder) by zero, which the processor refuses to do.",
        "causes": "A divisor variable that is 0, a counter that starts at 0, or a size that was never read in.",
        "concept": "Guard divisions: check the divisor before dividing.",
    },
    "StackOverflow": {
        "category": "recursion",
        "meaning": "A function kept calling itself until the call stack was full.",
        "causes": "A missing stopping case, or a recursive call whose argument never moves towards it.",
        "concept": "Every recursive function needs a case that returns without calling itself.",
    },
    "Aborted": {
        "category": "runtime",
        "meaning": "The program stopped itself: an assert() failed, abort() was called, or the runtime found broken memory.",
        "causes": "A failed assertion, freeing the same block twice, or writing past the end of a malloc'ed block.",
        "concept": "Read the last line the program printed: an assertion names the condition that was false.",
    },
    "CompileError": {
        "category": "syntax",
        "meaning": "The compiler could not translate the program, so it never ran.",
        "causes": "A missing `;` or brace on the line before the reported one, a misspelt name, or a missing #include / import.",
        "concept": "Fix the first error only and compile again: later messages are often its consequences.",
    },
    # ---- exceptions of C++, Java and JavaScript that a beginner meets
    "out_of_range": {
        "category": "indexing",
        "meaning": "A position outside the container was asked for with a checked access such as `.at(i)`.",
        "causes": "Off-by-one loop bounds, or reading from an empty container.",
        "concept": "Valid positions run from 0 to size()-1.",
    },
    "ArrayIndexOutOfBoundsException": {
        "category": "indexing",
        "meaning": "The program used an array position that does not exist.",
        "causes": "Off-by-one loop bounds (`i <= a.length`), or an empty array.",
        "concept": "An array of length n has indexes 0 … n-1.",
    },
    "NullPointerException": {
        "category": "references",
        "meaning": "The program used a variable that refers to no object (null) as if it did.",
        "causes": "An object that was declared but never created with `new`, or a method that returned null.",
        "concept": "Create the object before using it, or check for null first.",
    },
    "ArithmeticException": {
        "category": "arithmetic",
        "meaning": "The program divided a whole number by zero.",
        "causes": "A divisor variable that is 0, or the length of an empty collection.",
        "concept": "Guard divisions: check the divisor before dividing.",
    },
    "StackOverflowError": {
        "category": "recursion",
        "meaning": "A method kept calling itself until the call stack was full.",
        "causes": "A missing base case, or a recursive call that never moves towards it.",
        "concept": "Every recursive method needs a case that returns without calling itself.",
    },
    "InputMismatchException": {
        "category": "values",
        "meaning": "The Scanner was asked for a number but the next input was something else.",
        "causes": "Typing text where nextInt() expects digits, or reading values in a different order than they were typed.",
        "concept": "Read with the method that matches what will be typed (nextInt, nextDouble, nextLine).",
    },
    "NoSuchElementException": {
        "category": "input",
        "meaning": "The program asked for more input than it was given.",
        "causes": "More next…() calls than input lines.",
        "concept": "Every read needs a value: prepare one for each.",
    },
    "ReferenceError": {
        "category": "names",
        "meaning": "The program used a name that was never declared (or used a `let` / `const` before its line ran).",
        "causes": "A misspelt variable, or using a variable above the line that declares it.",
        "concept": "Declare a variable with let or const before the first use.",
    },
    "RangeError": {
        "category": "recursion",
        "meaning": "A value was outside what is allowed - most often the call stack filled up because a function kept calling itself.",
        "causes": "A missing base case in a recursive function, or an impossible array length.",
        "concept": "Every recursive function needs a case that returns without calling itself.",
    },
})

LIMIT_KNOWLEDGE = {
    "step_limit": {
        "category": "infinite_loop",
        "meaning": "The program was stopped because it ran for too many steps - it is probably stuck in an infinite loop.",
        "causes": "A loop condition that never becomes False because the variable it tests is not updated in the body.",
        "concept": "Every loop needs progress: something in the body must move the condition towards False.",
    },
    "timeout": {
        "category": "timeout",
        "meaning": "The program was stopped because it ran for too long.",
        "causes": "An infinite loop, a very large computation, or waiting (sleep).",
        "concept": "Estimate how many times each loop runs for your input.",
    },
}


def knowledge_for(error_type: str | None) -> dict[str, str]:
    return ERROR_KNOWLEDGE.get(error_type or "", {
        "category": "runtime",
        "meaning": "The program stopped because of an unexpected error.",
        "causes": "See the error message for details.",
        "concept": "Read the last line of the error first: it names the error type and the reason.",
    })


def enrich(error: dict | None) -> dict | None:
    """Attach the plain-language explanation to a raw error description."""
    if not error:
        return error
    info = knowledge_for(error.get("type"))
    return {**error, "category": info["category"], "friendly": info["meaning"],
            "common_causes": info["causes"], "concept": info["concept"]}
