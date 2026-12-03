import json
import os
import re
from dotenv import load_dotenv
from groq import Groq

load_dotenv()

client = None

MODEL_NAME = "openai/gpt-oss-120b"


def get_groq_client() -> Groq:
    """Return configured Groq client or raise a clear configuration error."""
    global client
    if client is None:
        api_key = os.getenv("GROQ_API_KEY")
        if not api_key:
            raise RuntimeError("GROQ_API_KEY is not configured")
        client = Groq(api_key=api_key)
    return client


def _extract_json_payload(raw_text: str) -> dict:
    """Parse JSON from model output, stripping optional markdown code fences."""
    cleaned = (raw_text or "").strip()
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned)
        cleaned = re.sub(r"\s*```$", "", cleaned)
    return json.loads(cleaned)


def _normalize_question(raw: dict, index: int) -> dict:
    """Validate and normalize an MCQ, Theory, or Coding question dictionary."""
    if not isinstance(raw, dict):
        raise ValueError(f"Question {index} must be an object")

    q_type = str(raw.get("type", "mcq")).strip().lower()
    if q_type not in {"mcq", "theory", "coding"}:
        raise ValueError(f"Question {index} has unsupported type: {q_type}")

    question_text = str(raw.get("question", "")).strip()
    if not question_text:
        raise ValueError(f"Question {index} is missing question text")

    if q_type == "mcq":
        options = raw.get("options")
        answer = str(raw.get("answer", "")).strip().upper()
        if not isinstance(options, dict) or set(options.keys()) != {"A", "B", "C", "D"}:
            raise ValueError(f"MCQ {index} must have options A, B, C, and D")
        if answer not in {"A", "B", "C", "D"}:
            raise ValueError(f"MCQ {index} has invalid answer: {answer}")
        return {
            "question_number": index,
            "type": "mcq",
            "question": question_text,
            "options": {k: str(options[k]) for k in ("A", "B", "C", "D")},
            "answer": answer,
            "explanation": str(raw.get("explanation", "")).strip(),
            "max_marks": 1,
        }

    if q_type == "theory":
        key_points = raw.get("expected_key_points") or []
        if isinstance(key_points, str):
            key_points = [pt.strip() for pt in key_points.splitlines() if pt.strip()]
        elif not isinstance(key_points, list):
            key_points = []
        key_points = [str(pt).strip() for pt in key_points if str(pt).strip()]

        return {
            "question_number": index,
            "type": "theory",
            "question": question_text,
            "expected_key_points": key_points,
            "sample_answer": str(raw.get("sample_answer", "")).strip(),
            "max_marks": 5,
        }

    # Coding question normalization
    func_name = str(raw.get("function_name", "solve")).strip()
    if not func_name.isidentifier():
        func_name = "solve"

    starter_code = str(raw.get("starter_code", "")).strip()
    if not starter_code or f"def {func_name}" not in starter_code:
        starter_code = f"def {func_name}(*args):\n    # Write your solution here\n    pass\n"

    raw_tests = raw.get("test_cases") or []
    if not isinstance(raw_tests, list) or not raw_tests:
        raise ValueError(f"Coding question {index} must include test_cases")

    normalized_tests = []
    for tc in raw_tests:
        if not isinstance(tc, dict) or "expected" not in tc:
            continue
        if "args" in tc:
            args = tc["args"] if isinstance(tc["args"], list) else [tc["args"]]
        elif "input" in tc:
            args = tc["input"] if isinstance(tc["input"], list) else [tc["input"]]
        else:
            continue
        normalized_tests.append(
            {
                "args": args,
                "expected": tc["expected"],
                "description": str(tc.get("description", "")).strip(),
            }
        )

    if not normalized_tests:
        raise ValueError(f"Coding question {index} has no valid test cases")

    return {
        "question_number": index,
        "type": "coding",
        "title": str(raw.get("title", f"Coding Challenge {index}")).strip(),
        "question": question_text,
        "language": "python",
        "function_name": func_name,
        "starter_code": starter_code,
        "test_cases": normalized_tests,
        "sample_solution": str(raw.get("sample_solution", "")).strip(),
        "max_marks": 10,
    }


def get_interview_questions(difficulty, interview_type, resume_text: str = None):
    """Generate 10 personalized interview questions (5 MCQ, 3 Theory, 2 Coding)."""
    resume_section = ""
    if resume_text:
        trimmed_resume = resume_text.strip()[:6000]
        resume_section = f"""
        Candidate Resume Content:
        {trimmed_resume}
        Tailor questions (especially Technical, Theory, and Coding problems) to the candidate's skills, projects, and experience in the resume.
        """

    prompt = f"""
    Generate an interview assessment with EXACTLY 10 questions across 3 question types:
    - Questions 1 to 5: type "mcq" (5 Multiple Choice Questions, max_marks: 1)
    - Questions 6 to 8: type "theory" (3 Theory/Conceptual Questions, max_marks: 5)
    - Questions 9 to 10: type "coding" (2 Python Coding Questions, max_marks: 10)

    Interview Topic / Type: {interview_type}
    Difficulty: {difficulty}

    {resume_section}

    Return ONLY valid JSON matching this exact structure:
    {{
        "questions": [
            {{
                "question_number": 1,
                "type": "mcq",
                "question": "Question text",
                "options": {{
                    "A": "Option A",
                    "B": "Option B",
                    "C": "Option C",
                    "D": "Option D"
                }},
                "answer": "B",
                "explanation": "Short explanation",
                "max_marks": 1
            }},
            {{
                "question_number": 6,
                "type": "theory",
                "question": "Detailed open-ended theory question",
                "expected_key_points": ["Key point 1", "Key point 2", "Key point 3"],
                "sample_answer": "Concise model answer covering all key points.",
                "max_marks": 5
            }},
            {{
                "question_number": 9,
                "type": "coding",
                "title": "Short Problem Title",
                "question": "Clear problem description, parameter types, return value, and examples.",
                "language": "python",
                "function_name": "solve_problem",
                "starter_code": "def solve_problem(nums):\\n    # Write your solution here\\n    pass\\n",
                "test_cases": [
                    {{"args": [[1, 2, 3]], "expected": 6, "description": "Standard input"}},
                    {{"args": [[]], "expected": 0, "description": "Empty input"}},
                    {{"args": [[-1, 5]], "expected": 4, "description": "Negative values"}}
                ],
                "sample_solution": "def solve_problem(nums):\\n    return sum(nums)\\n",
                "max_marks": 10
            }}
        ]
    }}

    Strict Rules:
    - Output MUST contain exactly 10 questions: 5 "mcq" (numbers 1-5), 3 "theory" (numbers 6-8), and 2 "coding" (numbers 9-10).
    - Every "mcq" must have options A, B, C, D and answer in A/B/C/D.
    - Every "theory" question must require a thoughtful written explanation (not yes/no) and include 3-4 expected_key_points and a sample_answer.
    - Every "coding" question must use Python, have a clean pure-function signature in starter_code matching function_name, require NO stdin/input() calls (arguments are passed directly to function_name(*args)), and include 3-4 deterministic JSON-serializable test_cases with "args" (a JSON array of arguments) and "expected" (exact return value).
    - Verify mentally that your sample_solution returns the exact "expected" value for every test case in "test_cases".
    - Return valid JSON only. No markdown or extra prose.
    """

    groq_client = get_groq_client()
    response = groq_client.chat.completions.create(
        model=MODEL_NAME,
        messages=[{"role": "user", "content": prompt}],
        response_format={"type": "json_object"},
        temperature=0.3,
    )

    result = response.choices[0].message.content
    data = _extract_json_payload(result)
    raw_questions = data.get("questions", [])

    if not isinstance(raw_questions, list) or len(raw_questions) < 3:
        raise ValueError(
            f"Expected structured questions list, received {len(raw_questions) if isinstance(raw_questions, list) else type(raw_questions)}"
        )

    normalized = [
        _normalize_question(q, idx)
        for idx, q in enumerate(raw_questions, start=1)
    ]

    types_present = {q["type"] for q in normalized}
    if types_present != {"mcq", "theory", "coding"}:
        raise ValueError(
            f"Expected all three question types (mcq, theory, coding), got {sorted(types_present)}"
        )

    return {"questions": normalized}
