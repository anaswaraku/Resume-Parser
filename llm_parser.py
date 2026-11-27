from groq import Groq
import json
import logging
import re
import os

from dotenv import load_dotenv
from pydantic import BaseModel, ValidationError
from ast_models import Education, Experience, ResumeAST
from typing import Optional

load_dotenv()
logger = logging.getLogger(__name__)

MAX_RESUME_CHARS = 10_000


class LLMParser:
    def __init__(self, api_key: str, model: str = "openai/gpt-oss-20b"):
        self.client = Groq(api_key=api_key)
        self.model = model

    def parse_with_llm(self, resume_text: str) -> ResumeAST:
        """Parse resume using LLM.
        Returns valid ResumeAST, or empty ResumeAST on any failure."""

        truncated = resume_text[:MAX_RESUME_CHARS]

        try:
            response = self.client.chat.completions.create(
                model=self.model,
                temperature=0,
                max_tokens=2048,
                response_format=self._resume_response_format(),
                messages=[
                    {"role": "system", "content": self._build_prompt()},
                    {"role": "user", "content": truncated},
                ],
            )
            llm_output = response.choices[0].message.content

            # Strip Markdown code fences if present (some models wrap JSON in ```json ... ```)
            content = llm_output.strip() if llm_output else ""
            if "```" in content:
                match = re.search(r"```(?:json)?\s*(.*?)\s*```", content, re.DOTALL)
                if match:
                    content = match.group(1).strip()

            try:
                data = json.loads(content)
            except json.JSONDecodeError:
                logger.warning("LLM returned empty or invalid JSON for resume parsing")
                return ResumeAST()

            try:
                return ResumeAST(**data)
            except ValidationError:
                logger.exception("LLM JSON failed schema validation")
                return ResumeAST()

        except Exception:
            logger.exception("Groq API error")
            return ResumeAST()

    def parse_experience_with_llm(self, experience_text: str) -> list[Experience]:
        """Extracts experience from a raw text block using a specialized LLM prompt."""
        if not experience_text or not experience_text.strip():
            return []

        truncated = experience_text[:MAX_RESUME_CHARS]
        prompt = self._build_experience_prompt()

        try:
            response = self.client.chat.completions.create(
                model=self.model,
                temperature=0,
                max_tokens=2048,
                response_format=self._experience_response_format(),
                messages=[
                    {"role": "system", "content": prompt},
                    {"role": "user", "content": truncated},
                ],
            )
            llm_output = response.choices[0].message.content

            content = llm_output.strip() if llm_output else ""
            if "```" in content:
                match = re.search(r"```(?:json)?\s*(.*?)\s*```", content, re.DOTALL)
                if match:
                    content = match.group(1).strip()

            try:
                data = json.loads(content)
                # The prompt asks for {"experience": [...]}, so we extract that.
                experience_list = data.get("experience", [])
                if isinstance(experience_list, list):
                    # Use Pydantic to validate each item
                    return [Experience(**item) for item in experience_list]
                return []
            except (json.JSONDecodeError, ValidationError):
                logger.warning("LLM returned invalid JSON or an invalid experience schema")
                return []

        except Exception:
            logger.exception("Groq API error during experience parsing")
            return []

    def extract_jd_skills_with_llm(self, jd_text: str) -> list[str]:
        """Extract skills from a job description using LLM."""
        truncated = jd_text[:MAX_RESUME_CHARS]
        try:
            response = self.client.chat.completions.create(
                model=self.model,
                temperature=0,
                max_tokens=1024,
                response_format=self._skills_response_format(),
                messages=[
                    {
                        "role": "system",
                        "content": 'You are an expert technical recruiter. Extract key technical skills, frameworks, and tools from the job description. Exclude generic soft skills such as "communication" and "teamwork". Return ONLY this JSON object: {"skills": ["Python", "AWS", "Docker", "Kubernetes", "CI/CD"]}. Use an empty array when no technical skills are present.',
                    },
                    {"role": "user", "content": truncated},
                ],
            )
            llm_output = response.choices[0].message.content
            content = llm_output.strip() if llm_output else ""
            if "```" in content:
                match = re.search(r"```(?:json)?\s*(.*?)\s*```", content, re.DOTALL)
                if match:
                    content = match.group(1).strip()
            data = json.loads(content)
            if isinstance(data, dict) and isinstance(data.get("skills"), list):
                return [str(item) for item in data["skills"]]
            return []
        except Exception:
            logger.exception("Groq API error while extracting JD skills")
            return []

    def _build_experience_prompt(self) -> str:
        return """You are an expert resume parser. The following text is the Experience/Work History section of a resume. Your task is to extract structured experience entries from it and return it as a valid JSON object.

Schema:
{
  "experience": [
    {"company": "string | null", "role": "string | null", "start_date": "string | null", "end_date": "string | null", "description": "string | null"}
  ]
}

Rules:
- Adhere strictly to the JSON schema. Return ONLY the JSON object, with no additional text, explanations, or markdown fences.
- For the "description" field, preserve the original text, including bullet points and newlines.
- Extract dates to the "YYYY-MM" format if possible. If only the year is available, use "YYYY". If a date is ongoing (e.g., "Present"), set the end_date to null. If a date is missing, use null.
- Return an empty array `[]` for the "experience" key if no experience is found.
- One object per distinct employer/role.
"""

    @staticmethod
    def _nullable_string_schema() -> dict:
        return {"anyOf": [{"type": "string"}, {"type": "null"}]}

    def _resume_response_format(self) -> dict:
        nullable = self._nullable_string_schema()
        education = {
            "type": "object",
            "properties": {
                "degree": nullable, "school": nullable,
                "start_date": nullable, "end_date": nullable,
            },
            "required": ["degree", "school", "start_date", "end_date"],
            "additionalProperties": False,
        }
        schema = {
            "type": "object",
            "properties": {
                "name": nullable, "email": nullable, "phone": nullable,
                "education": {"type": "array", "items": education},
                "experience": {"type": "array", "items": {"type": "object", "properties": {}, "additionalProperties": False}},
                "skills": {"type": "array", "items": {"type": "string"}},
            },
            "required": ["name", "email", "phone", "education", "experience", "skills"],
            "additionalProperties": False,
        }
        return {"type": "json_schema", "json_schema": {"name": "resume", "strict": True, "schema": schema}}

    def _experience_response_format(self) -> dict:
        nullable = self._nullable_string_schema()
        item = {
            "type": "object",
            "properties": {
                "company": nullable, "role": nullable, "start_date": nullable,
                "end_date": nullable, "description": nullable,
            },
            "required": ["company", "role", "start_date", "end_date", "description"],
            "additionalProperties": False,
        }
        schema = {
            "type": "object",
            "properties": {"experience": {"type": "array", "items": item}},
            "required": ["experience"],
            "additionalProperties": False,
        }
        return {"type": "json_schema", "json_schema": {"name": "experience", "strict": True, "schema": schema}}

    @staticmethod
    def _skills_response_format() -> dict:
        schema = {
            "type": "object",
            "properties": {"skills": {"type": "array", "items": {"type": "string"}}},
            "required": ["skills"],
            "additionalProperties": False,
        }
        return {"type": "json_schema", "json_schema": {"name": "job_skills", "strict": True, "schema": schema}}

    def _build_prompt(self) -> str:
        return """You are an expert resume parser. Your task is to extract structured information from the provided resume text and return it as a valid JSON object. Do NOT extract the 'experience' or 'work history' section; that is handled separately.
 
Schema:
{
  "name": "string | null",
  "email": "string | null",
  "phone": "string | null",
  "education": [{"degree": "string", "school": "string", "start_date": "string | null", "end_date": "string | null"}],
  "experience": [],
  "skills": ["string"]
}
 
Rules:
- Adhere strictly to the JSON schema. Return ONLY the JSON object, with no additional text, explanations, or markdown fences.
- Extract dates to the "YYYY-MM" format if possible. If only the year is available, use "YYYY". If a date is ongoing (e.g., "Present"), set the end_date to null. If a date is missing, use null.
- For the "skills" section, extract concrete technical skills, tools, and programming languages. Avoid generic soft skills like "teamwork" or "communication".
- If a top-level field (like "name" or "email") is not found, its value should be null.
- If a section like "education" is not found, return an empty array `[]`.
"""
