"""Safe code execution sandbox and multi-type interview evaluation."""

import ast
import json
import math
import os
import re
import subprocess
import sys
from typing import Any

from test_groq import MODEL_NAME, _extract_json_payload, get_groq_client

SAFE_MODULES = frozenset(
    {
        "math",
        "collections",
        "itertools",
        "functools",
        "heapq",
        "bisect",
        "re",
        "string",
        "typing",
        "dataclasses",
        "json",
        "statistics",
        "decimal",
        "fractions",
        "random",
        "copy",
        "operator",
    }
)

BLOCKED_CALLS = frozenset(
    {
        "eval",
        "exec",
        "compile",
        "open",
        "__import__",
        "globals",
        "locals",
        "vars",
        "dir",
        "getattr",
        "setattr",
        "delattr",
        "breakpoint",
        "input",
        "exit",
        "quit",
        "memoryview",
    }
)

BLOCKED_ATTRS = frozenset(
    {
        "__subclasses__",
        "__bases__",
        "__mro__",
        "__globals__",
        "__code__",
        "__builtins__",
        "__class__",
        "__dict__",
        "__closure__",
        "__import__",
        "__loader__",
        "__spec__",
    }
)

_SANDBOX_RUNNER = r"""
import builtins
import contextlib
import copy
import io
import json
import math
import sys

SAFE_MODULES = {
    "math", "collections", "itertools", "functools", "heapq", "bisect",
    "re", "string", "typing", "dataclasses", "json", "statistics",
    "decimal", "fractions", "random", "copy", "operator",
}

def safe_import(name, globals=None, locals=None, fromlist=(), level=0):
    top = name.split(".")[0]
    if top not in SAFE_MODULES:
        raise ImportError(f"Module '{top}' is not allowed in the sandbox")
    return builtins.__import__(name, globals, locals, fromlist, level)

SAFE_BUILTINS = {
    "abs": abs, "all": all, "any": any, "ascii": ascii, "bin": bin,
    "bool": bool, "bytearray": bytearray, "bytes": bytes, "callable": callable,
    "chr": chr, "complex": complex, "dict": dict, "divmod": divmod,
    "enumerate": enumerate, "filter": filter, "float": float, "format": format,
    "frozenset": frozenset, "hash": hash, "hex": hex, "int": int,
    "isinstance": isinstance, "issubclass": issubclass, "iter": iter,
    "len": len, "list": list, "map": map, "max": max, "min": min,
    "next": next, "object": object, "oct": oct, "ord": ord, "pow": pow,
    "print": print, "range": range, "repr": repr, "reversed": reversed,
    "round": round, "set": set, "slice": slice, "sorted": sorted,
    "str": str, "sum": sum, "tuple": tuple, "type": type, "zip": zip,
    "Exception": Exception, "ValueError": ValueError, "TypeError": TypeError,
    "IndexError": IndexError, "KeyError": KeyError,
    "ZeroDivisionError": ZeroDivisionError, "RuntimeError": RuntimeError,
    "StopIteration": StopIteration, "AssertionError": AssertionError,
    "__import__": safe_import,
}

def values_equal(actual, expected):
    if isinstance(expected, bool) or isinstance(actual, bool):
        return type(actual) is type(expected) and actual == expected
    if isinstance(expected, float) or isinstance(actual, float):
        if isinstance(actual, (int, float)) and isinstance(expected, (int, float)):
            return math.isclose(float(actual), float(expected), rel_tol=1e-5, abs_tol=1e-6)
        return False
    if isinstance(expected, list) and isinstance(actual, (list, tuple)):
        return len(actual) == len(expected) and all(values_equal(a, e) for a, e in zip(actual, expected))
    if isinstance(expected, dict) and isinstance(actual, dict):
        return set(actual.keys()) == set(expected.keys()) and all(
            values_equal(actual[k], expected[k]) for k in expected
        )
    return actual == expected

def to_json_safe(val):
    if isinstance(val, tuple):
        return [to_json_safe(v) for v in val]
    if isinstance(val, list):
        return [to_json_safe(v) for v in val]
    if isinstance(val, dict):
        return {str(k): to_json_safe(v) for k, v in val.items()}
    if isinstance(val, set):
        return sorted([to_json_safe(v) for v in val], key=str)
    if isinstance(val, (str, int, float, bool)) or val is None:
        return val
    return repr(val)

def main():
    payload = json.loads(sys.stdin.read())
    code = payload["code"]
    function_name = payload["function_name"]
    test_cases = payload["test_cases"]

    namespace = {"__builtins__": SAFE_BUILTINS}
    compile_stdout = io.StringIO()
    try:
        compiled = compile(code, "<candidate_solution>", "exec")
        with contextlib.redirect_stdout(compile_stdout):
            exec(compiled, namespace, namespace)
    except Exception as exc:
        print(json.dumps({
            "ok": False,
            "execution_error": f"{type(exc).__name__}: {exc}",
            "test_results": [],
        }))
        return

    target_fn = namespace.get(function_name)
    note = ""
    if not callable(target_fn):
        user_callables = [
            (k, v) for k, v in namespace.items()
            if not k.startswith("_") and callable(v) and getattr(v, "__module__", None) != "builtins"
            and k not in SAFE_MODULES
        ]
        if len(user_callables) == 1:
            alt_name, target_fn = user_callables[0]
            note = f"Expected '{function_name}', ran '{alt_name}' instead."
        else:
            print(json.dumps({
                "ok": False,
                "execution_error": f"Function '{function_name}' is not defined.",
                "test_results": [],
            }))
            return

    results = []
    for idx, tc in enumerate(test_cases, start=1):
        args = copy.deepcopy(tc.get("args", []))
        expected = tc.get("expected")
        stdout_buf = io.StringIO()
        try:
            with contextlib.redirect_stdout(stdout_buf):
                actual = target_fn(*args)
            passed = values_equal(actual, expected)
            results.append({
                "test_number": idx,
                "description": tc.get("description", f"Test {idx}"),
                "input": tc.get("args", []),
                "expected": expected,
                "actual": to_json_safe(actual),
                "passed": bool(passed),
                "stdout": stdout_buf.getvalue()[:500],
                "error": None,
            })
        except Exception as exc:
            results.append({
                "test_number": idx,
                "description": tc.get("description", f"Test {idx}"),
                "input": tc.get("args", []),
                "expected": expected,
                "actual": None,
                "passed": False,
                "stdout": stdout_buf.getvalue()[:500],
                "error": f"{type(exc).__name__}: {exc}",
            })

    print(json.dumps({
        "ok": True,
        "execution_error": note or None,
        "test_results": results,
    }))

if __name__ == "__main__":
    main()
"""


def _is_stub_only(tree: ast.AST) -> bool:
    """Return True if all function bodies contain only pass, Ellipsis, or docstrings."""
    func_defs = [node for node in ast.walk(tree) if isinstance(node, ast.FunctionDef)]
    if not func_defs:
        return False
    for fn in func_defs:
        for stmt in fn.body:
            if isinstance(stmt, ast.Pass):
                continue
            if isinstance(stmt, ast.Expr) and isinstance(stmt.value, ast.Constant):
                if stmt.value.value is Ellipsis or isinstance(stmt.value.value, str):
                    continue
            return False
    return True


def _validate_code_ast(code: str) -> tuple[bool, str | None]:
    """Validate syntax and reject unsafe imports, builtins, or dunder escapes."""
    if not code or not code.strip():
        return False, "No code was submitted."

    try:
        tree = ast.parse(code)
    except SyntaxError as exc:
        return False, f"SyntaxError at line {exc.lineno}: {exc.msg}"

    if _is_stub_only(tree):
        return False, "Solution only contains placeholder 'pass' statements."

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                top = alias.name.split(".")[0]
                if top not in SAFE_MODULES:
                    return False, f"Import of module '{top}' is not permitted."
        elif isinstance(node, ast.ImportFrom):
            top = (node.module or "").split(".")[0]
            if top not in SAFE_MODULES:
                return False, f"Import from module '{top}' is not permitted."
        elif isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
            if node.func.id in BLOCKED_CALLS:
                return False, f"Use of '{node.func.id}()' is not permitted in the sandbox."
        elif isinstance(node, ast.Attribute):
            if node.attr in BLOCKED_ATTRS:
                return False, f"Access to attribute '{node.attr}' is not permitted."

    return True, None


def execute_python_code(
    code: str,
    function_name: str,
    test_cases: list[dict],
    timeout_seconds: float = 4.0,
) -> dict[str, Any]:
    """Execute Python candidate code in an isolated subprocess against test cases."""
    total_tests = len(test_cases)
    valid, validation_error = _validate_code_ast(code)
    if not valid:
        return {
            "valid": False,
            "execution_error": validation_error,
            "passed_count": 0,
            "total_tests": total_tests,
            "test_results": [
                {
                    "test_number": idx,
                    "description": tc.get("description", f"Test {idx}"),
                    "input": tc.get("args", []),
                    "expected": tc.get("expected"),
                    "actual": None,
                    "passed": False,
                    "stdout": "",
                    "error": validation_error,
                }
                for idx, tc in enumerate(test_cases, start=1)
            ],
        }

    payload = json.dumps(
        {
            "code": code,
            "function_name": function_name,
            "test_cases": test_cases,
        }
    )

    try:
        proc = subprocess.run(
            [sys.executable, "-I", "-c", _SANDBOX_RUNNER],
            input=payload,
            capture_output=True,
            text=True,
            timeout=timeout_seconds,
            env={
                "PATH": os.environ.get("PATH", ""),
                "SYSTEMROOT": os.environ.get("SYSTEMROOT", ""),
                "PYTHONIOENCODING": "utf-8",
            },
        )
    except subprocess.TimeoutExpired:
        msg = f"Execution timed out after {timeout_seconds:.0f}s (possible infinite loop)."
        return {
            "valid": False,
            "execution_error": msg,
            "passed_count": 0,
            "total_tests": total_tests,
            "test_results": [
                {
                    "test_number": idx,
                    "description": tc.get("description", f"Test {idx}"),
                    "input": tc.get("args", []),
                    "expected": tc.get("expected"),
                    "actual": None,
                    "passed": False,
                    "stdout": "",
                    "error": msg,
                }
                for idx, tc in enumerate(test_cases, start=1)
            ],
        }

    if proc.returncode != 0 or not proc.stdout.strip():
        err = (proc.stderr or "Code execution failed in sandbox.").strip()[:400]
        return {
            "valid": False,
            "execution_error": err,
            "passed_count": 0,
            "total_tests": total_tests,
            "test_results": [
                {
                    "test_number": idx,
                    "description": tc.get("description", f"Test {idx}"),
                    "input": tc.get("args", []),
                    "expected": tc.get("expected"),
                    "actual": None,
                    "passed": False,
                    "stdout": "",
                    "error": err,
                }
                for idx, tc in enumerate(test_cases, start=1)
            ],
        }

    try:
        runner_out = json.loads(proc.stdout.strip())
    except json.JSONDecodeError:
        return {
            "valid": False,
            "execution_error": "Sandbox returned malformed output.",
            "passed_count": 0,
            "total_tests": total_tests,
            "test_results": [],
        }

    test_results = runner_out.get("test_results", [])
    passed_count = sum(1 for r in test_results if r.get("passed"))

    if not runner_out.get("ok") and not test_results:
        err = runner_out.get("execution_error", "Execution error")
        test_results = [
            {
                "test_number": idx,
                "description": tc.get("description", f"Test {idx}"),
                "input": tc.get("args", []),
                "expected": tc.get("expected"),
                "actual": None,
                "passed": False,
                "stdout": "",
                "error": err,
            }
            for idx, tc in enumerate(test_cases, start=1)
        ]

    return {
        "valid": bool(runner_out.get("ok")),
        "execution_error": runner_out.get("execution_error"),
        "passed_count": passed_count,
        "total_tests": total_tests,
        "test_results": test_results,
    }


def _fallback_theory_grade(question: dict, answer: str) -> tuple[float, str]:
    """Deterministic fallback scoring for theory answers if AI call fails."""
    max_marks = float(question.get("max_marks", 5))
    cleaned = (answer or "").strip()
    if len(cleaned) < 3:
        return 0.0, "No answer was provided."

    key_points = question.get("expected_key_points") or []
    lower_ans = cleaned.lower()
    matched = 0
    for point in key_points:
        words = [w for w in re.findall(r"[a-z0-9]+", point.lower()) if len(w) > 3]
        if words and any(w in lower_ans for w in words):
            matched += 1

    if key_points:
        ratio = matched / len(key_points)
    else:
        ratio = min(1.0, len(cleaned.split()) / 40.0)

    marks = round(max_marks * min(1.0, max(0.2, ratio)) * 2) / 2
    feedback = (
        f"Matched {matched} of {len(key_points)} expected concepts."
        if key_points
        else "Answer recorded and evaluated on completeness."
    )
    return marks, feedback


def _ai_evaluate_open_responses(
    theory_items: list[dict],
    coding_items: list[dict],
    mcq_summary: dict,
    difficulty: str,
    interview_type: str,
) -> dict:
    """Call Groq once to evaluate theory answers, coding quality, and overall summary."""
    prompt_payload = {
        "difficulty": difficulty,
        "interview_type": interview_type,
        "mcq_summary": mcq_summary,
        "theory_questions": [
            {
                "question_number": item["question_number"],
                "question": item["question"],
                "expected_key_points": item.get("expected_key_points", []),
                "sample_answer": item.get("sample_answer", ""),
                "candidate_answer": item["candidate_answer"],
                "max_marks": item["max_marks"],
            }
            for item in theory_items
            if item["candidate_answer"].strip()
        ],
        "coding_questions": [
            {
                "question_number": item["question_number"],
                "title": item.get("title", ""),
                "question": item["question"],
                "candidate_code": item["candidate_code"],
                "passed_tests": item["exec_result"]["passed_count"],
                "total_tests": item["exec_result"]["total_tests"],
                "execution_error": item["exec_result"]["execution_error"],
                "valid_execution": item["exec_result"]["valid"],
            }
            for item in coding_items
            if item["candidate_code"].strip()
        ],
    }

    prompt = f"""
    You are a senior technical interviewer evaluating a candidate's interview submission.

    Submission Data:
    {json.dumps(prompt_payload)}

    Instructions:
    1. For each item in "theory_questions":
       - Evaluate relevance, correctness, and completeness against the question and expected_key_points.
       - Award "marks" between 0 and max_marks (increments of 0.5).
       - Provide 1-2 sentences of clear, specific "feedback".
    2. For each item in "coding_questions":
       - Use the ACTUAL sandbox execution results ("passed_tests", "total_tests", "execution_error", "valid_execution").
       - Award "quality_marks" between 0 and 3.0 for code quality, readability, edge-case handling, and algorithmic efficiency.
       - IMPORTANT: If "valid_execution" is false or "passed_tests" is 0, quality_marks MUST be <= 1.0 (0 if code has syntax/security errors or is empty/stub).
       - Provide 1-2 sentences of "feedback" addressing logical correctness and code quality.
    3. Provide an overall interview assessment based on ALL three sections (MCQ, Theory, Coding):
       - "performance_feedback": 2-3 sentences summarizing overall readiness.
       - "strengths": list of 2-4 concise bullet strings.
       - "weaknesses": list of 2-4 concise bullet strings.
       - "suggestions": list of 3-4 actionable improvement suggestions.

    Return ONLY valid JSON in this format:
    {{
        "theory_evaluations": {{
            "6": {{"marks": 4.0, "feedback": "..."}}
        }},
        "coding_evaluations": {{
            "9": {{"quality_marks": 2.5, "feedback": "..."}}
        }},
        "summary": {{
            "performance_feedback": "...",
            "strengths": ["..."],
            "weaknesses": ["..."],
            "suggestions": ["..."]
        }}
    }}
    """

    groq_client = get_groq_client()
    response = groq_client.chat.completions.create(
        model=MODEL_NAME,
        messages=[{"role": "user", "content": prompt}],
        response_format={"type": "json_object"},
        temperature=0.2,
    )
    return _extract_json_payload(response.choices[0].message.content)


def _fallback_summary(
    mcq_score: float,
    mcq_max: float,
    theory_score: float,
    theory_max: float,
    coding_score: float,
    coding_max: float,
    percentage: float,
) -> dict:
    """Generate deterministic overall feedback if AI summary is unavailable."""
    strengths = []
    weaknesses = []
    suggestions = []

    if mcq_max and (mcq_score / mcq_max) >= 0.7:
        strengths.append("Strong conceptual recall on Multiple Choice Questions.")
    elif mcq_max:
        weaknesses.append("Needs stronger foundational accuracy on MCQ concepts.")
        suggestions.append("Review core fundamentals and practice timed concept quizzes.")

    if theory_max and (theory_score / theory_max) >= 0.6:
        strengths.append("Clear written explanations on Theory questions.")
    elif theory_max:
        weaknesses.append("Theory answers lacked completeness or key technical details.")
        suggestions.append("Structure theory answers with definitions, trade-offs, and examples.")

    if coding_max and (coding_score / coding_max) >= 0.6:
        strengths.append("Solid problem-solving and code execution results on Coding tasks.")
    elif coding_max:
        weaknesses.append("Coding solutions failed several test cases or edge conditions.")
        suggestions.append("Trace edge cases (empty inputs, duplicates, boundaries) before submitting code.")

    if not strengths:
        strengths.append("Completed the full multi-format assessment.")
    if not weaknesses:
        weaknesses.append("Minor edge cases and depth improvements remain.")
    if len(suggestions) < 2:
        suggestions.append("Practice explaining architecture decisions and writing clean, tested Python functions.")

    return {
        "performance_feedback": (
            f"You achieved an overall score of {percentage}% across MCQ, Theory, and Coding sections."
        ),
        "strengths": strengths,
        "weaknesses": weaknesses,
        "suggestions": suggestions,
    }


def evaluate_interview(
    questions: list[dict],
    user_answers: dict[str, Any],
    difficulty: str,
    interview_type: str,
) -> dict[str, Any]:
    """Evaluate MCQ, Theory, and Coding answers and return complete scores & feedback."""
    mcq_score = 0.0
    mcq_max = 0.0
    theory_score = 0.0
    theory_max = 0.0
    coding_score = 0.0
    coding_max = 0.0
    correct_answers = 0

    mcq_items = []
    theory_items = []
    coding_items = []

    for q in questions:
        q_num = q["question_number"]
        q_key = str(q_num)
        q_type = q.get("type", "mcq")
        raw_answer = user_answers.get(q_key)

        if q_type == "mcq":
            selected = raw_answer if raw_answer in {"A", "B", "C", "D"} else None
            correct = q.get("answer")
            max_marks = float(q.get("max_marks", 1))
            is_correct = selected is not None and selected == correct
            marks = max_marks if is_correct else 0.0
            mcq_score += marks
            mcq_max += max_marks
            if is_correct:
                correct_answers += 1

            mcq_items.append(
                {
                    "question_number": q_num,
                    "type": "mcq",
                    "question": q["question"],
                    "options": q.get("options", {}),
                    "selected_answer": selected,
                    "correct_answer": correct,
                    "is_correct": is_correct,
                    "marks": marks,
                    "max_marks": max_marks,
                    "explanation": q.get("explanation", ""),
                    "feedback": q.get("explanation", ""),
                }
            )

        elif q_type == "theory":
            text_ans = str(raw_answer or "").strip()
            max_marks = float(q.get("max_marks", 5))
            theory_max += max_marks
            theory_items.append(
                {
                    "question_number": q_num,
                    "type": "theory",
                    "question": q["question"],
                    "expected_key_points": q.get("expected_key_points", []),
                    "sample_answer": q.get("sample_answer", ""),
                    "candidate_answer": text_ans,
                    "max_marks": max_marks,
                }
            )

        elif q_type == "coding":
            code_ans = str(raw_answer or "")
            max_marks = float(q.get("max_marks", 10))
            coding_max += max_marks
            exec_result = execute_python_code(
                code=code_ans,
                function_name=q.get("function_name", "solve"),
                test_cases=q.get("test_cases", []),
            )
            coding_items.append(
                {
                    "question_number": q_num,
                    "type": "coding",
                    "title": q.get("title", f"Coding Challenge {q_num}"),
                    "question": q["question"],
                    "language": q.get("language", "python"),
                    "function_name": q.get("function_name", "solve"),
                    "sample_solution": q.get("sample_solution", ""),
                    "candidate_code": code_ans,
                    "exec_result": exec_result,
                    "max_marks": max_marks,
                }
            )

    ai_data = {}
    has_open_work = any(i["candidate_answer"] for i in theory_items) or any(
        i["candidate_code"].strip() for i in coding_items
    )
    if has_open_work or theory_items or coding_items:
        try:
            ai_data = _ai_evaluate_open_responses(
                theory_items=theory_items,
                coding_items=coding_items,
                mcq_summary={"score": mcq_score, "max_score": mcq_max},
                difficulty=difficulty,
                interview_type=interview_type,
            )
        except Exception:
            ai_data = {}

    theory_ai = ai_data.get("theory_evaluations", {}) if isinstance(ai_data, dict) else {}
    coding_ai = ai_data.get("coding_evaluations", {}) if isinstance(ai_data, dict) else {}

    evaluated_theory = []
    for item in theory_items:
        q_key = str(item["question_number"])
        max_marks = item["max_marks"]
        ans = item["candidate_answer"]

        if len(ans) < 3:
            marks = 0.0
            feedback = "No answer was provided."
        elif q_key in theory_ai and isinstance(theory_ai[q_key], dict):
            raw_m = float(theory_ai[q_key].get("marks", 0))
            marks = round(min(max_marks, max(0.0, raw_m)) * 2) / 2
            feedback = str(theory_ai[q_key].get("feedback", "")).strip() or "Evaluated by AI."
        else:
            marks, feedback = _fallback_theory_grade(item, ans)

        is_correct = marks >= (0.6 * max_marks)
        if is_correct:
            correct_answers += 1
        theory_score += marks

        evaluated_theory.append(
            {
                "question_number": item["question_number"],
                "type": "theory",
                "question": item["question"],
                "candidate_answer": ans,
                "expected_key_points": item["expected_key_points"],
                "sample_answer": item["sample_answer"],
                "marks": marks,
                "max_marks": max_marks,
                "is_correct": is_correct,
                "feedback": feedback,
            }
        )

    evaluated_coding = []
    for item in coding_items:
        q_key = str(item["question_number"])
        max_marks = item["max_marks"]
        exec_res = item["exec_result"]
        passed = exec_res["passed_count"]
        total_t = exec_res["total_tests"]

        if not exec_res["valid"] and passed == 0:
            test_marks = 0.0
            quality_marks = 0.0
            default_fb = exec_res["execution_error"] or "Code failed validation or execution."
        else:
            test_marks = round((7.0 * passed / total_t), 2) if total_t else 0.0
            ai_entry = coding_ai.get(q_key) if isinstance(coding_ai, dict) else None
            if isinstance(ai_entry, dict):
                raw_q = float(ai_entry.get("quality_marks", 0))
                max_q = 3.0 if passed == total_t else (2.0 if passed > 0 else 0.5)
                quality_marks = round(min(max_q, max(0.0, raw_q)) * 2) / 2
                default_fb = str(ai_entry.get("feedback", "")).strip()
            else:
                quality_marks = 3.0 if passed == total_t else (1.5 if passed > 0 else 0.0)
                default_fb = (
                    f"Passed {passed}/{total_t} test cases."
                    if passed == total_t
                    else f"Passed {passed}/{total_t} test cases. Review failing test outputs."
                )
            if exec_res["execution_error"] and exec_res["execution_error"] not in default_fb:
                default_fb = f"{default_fb} ({exec_res['execution_error']})".strip()

        marks = round(min(max_marks, test_marks + quality_marks), 2)
        is_correct = total_t > 0 and passed == total_t
        if is_correct:
            correct_answers += 1
        coding_score += marks

        evaluated_coding.append(
            {
                "question_number": item["question_number"],
                "type": "coding",
                "title": item["title"],
                "question": item["question"],
                "language": item["language"],
                "function_name": item["function_name"],
                "candidate_code": item["candidate_code"],
                "sample_solution": item["sample_solution"],
                "passed_tests": passed,
                "total_tests": total_t,
                "test_results": exec_res["test_results"],
                "execution_error": exec_res["execution_error"],
                "marks": marks,
                "max_marks": max_marks,
                "is_correct": is_correct,
                "feedback": default_fb,
            }
        )

    all_evaluations = sorted(
        mcq_items + evaluated_theory + evaluated_coding,
        key=lambda x: x["question_number"],
    )

    total_score = round(mcq_score + theory_score + coding_score, 2)
    max_score = round(mcq_max + theory_max + coding_max, 2)
    percentage = round((total_score * 100.0 / max_score), 2) if max_score else 0.0

    raw_summary = ai_data.get("summary") if isinstance(ai_data, dict) else None
    if isinstance(raw_summary, dict) and raw_summary.get("performance_feedback"):
        summary = {
            "performance_feedback": str(raw_summary.get("performance_feedback", "")).strip(),
            "strengths": [str(s) for s in (raw_summary.get("strengths") or []) if str(s).strip()],
            "weaknesses": [str(w) for w in (raw_summary.get("weaknesses") or []) if str(w).strip()],
            "suggestions": [str(s) for s in (raw_summary.get("suggestions") or []) if str(s).strip()],
        }
    else:
        summary = _fallback_summary(
            mcq_score, mcq_max, theory_score, theory_max, coding_score, coding_max, percentage
        )

    return {
        "total_questions": len(questions),
        "correct_answers": correct_answers,
        "score": total_score,
        "max_score": max_score,
        "mcq_score": round(mcq_score, 2),
        "mcq_max_score": round(mcq_max, 2),
        "theory_score": round(theory_score, 2),
        "theory_max_score": round(theory_max, 2),
        "coding_score": round(coding_score, 2),
        "coding_max_score": round(coding_max, 2),
        "percentage": percentage,
        "evaluations": all_evaluations,
        "summary": summary,
    }
