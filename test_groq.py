
import os
from dotenv import load_dotenv
from groq import Groq
import json

load_dotenv()
client = Groq(api_key=os.getenv("GROQ_API_KEY"))


def get_interview_questions(difficulty, interview_type):
    

    prompt = f"""
                Generate 15 interview MCQs.

                Interview Type: {interview_type}
                Difficulty: {difficulty}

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
                        }}
                    ]
                }}

                Requirements:
                - Generate exactly 5 questions.
                - Each question must have 4 options.
                - Answer must be A, B, C, or D.
                - Include a short explanation.
                - No Markdown or extra text.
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

    return json.loads(result)


# # One API call
# result = get_interview_questions("Easy", "HR")

# print(result)
