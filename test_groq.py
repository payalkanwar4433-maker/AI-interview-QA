
import os
import json
from dotenv import load_dotenv
from groq import Groq

load_dotenv()

client = Groq(api_key=os.getenv("GROQ_API_KEY"))


def get_interview_questions(difficulty, interview_type, resume_text: str = None):

    resume_section = ""

    if resume_text:
        resume_section = f"""
        Resume Content:
        {resume_text}
        Generate questions based on the candidate's resume.
        """

    prompt = f"""
    Generate exactly 15 interview MCQ questions.

    Interview Type: {interview_type}
    Difficulty: {difficulty}

    {resume_section}

    Return ONLY valid JSON in this format:

    {{
        "questions": [
            {{
                "question_number": 1,
                "question": "Question text",
                "options": {{
                    "A": "Option A",
                    "B": "Option B",
                    "C": "Option C",
                    "D": "Option D"
                }},
                "answer": "B",
                "explanation": "Short explanation"
            }}
        ]
    }}

    Requirements:
    - Generate exactly 15 different questions.
    - Question numbers must be 1 to 15.
    - Every question must have exactly 4 options.
    - Answer must be A, B, C, or D.
    - Include a short explanation for every question.
    - Follow the selected interview type and difficulty.
    - Return valid JSON only.
    - Do not return Markdown or extra text.
    """

    response = client.chat.completions.create(
        model="openai/gpt-oss-120b",
        messages=[
            {
                "role": "user",
                "content": prompt
            }
        ],
        temperature=0.3
    )

    result = response.choices[0].message.content

    data = json.loads(result)

    questions = data.get("questions", [])

    if len(questions) != 15:
        raise ValueError(
            f"Expected 15 questions, but received {len(questions)}"
        )

    return data
