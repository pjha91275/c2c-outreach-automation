"""Client-specific resume customizer hook for Tanuja Reddy."""

from __future__ import annotations

from pathlib import Path

from resume_customizer import customize_resume_document


def customize_tanuja_resume(
    source_resume: str | Path,
    job_description: str,
    candidate_name: str = "Tanuja Reddy",
    role: str = "Data Scientist",
    convert_to_pdf: bool = True,
) -> Path:
    """Customize Tanuja's Data Science resume while preserving table and bullet styling."""
    return customize_resume_document(
        source_resume=source_resume,
        job_description=job_description,
        candidate_name=candidate_name,
        role=role,
        convert_to_pdf=convert_to_pdf,
    )
