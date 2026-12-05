"""AI-powered style-preserving resume customizer (DOCX/PDF -> tailored DOCX -> PDF)."""

from __future__ import annotations

import json
import os
import re
import subprocess
import time
from pathlib import Path
from typing import Any

import requests
from docx import Document
from docx.document import Document as DocxDocument
from dotenv import load_dotenv

from client_config import JD_KEYWORDS
from lock_util import word_com_lock

PROJECT_ROOT = Path(__file__).resolve().parent
ENV_FILE = PROJECT_ROOT / ".env"
load_dotenv(ENV_FILE, override=True)

SCRATCH_DIR = Path("scratch")

SUMMARY_HEADERS = ("professional summary", "summary", "executive summary", "profile summary", "career summary")
SKILLS_HEADERS = ("technical skills", "skills", "core competencies", "technologies")
EXPERIENCE_HEADERS = ("project experience", "professional experience", "experience", "work experience", "projects")
END_EXPERIENCE_HEADERS = ("education", "certifications", "awards", "publications", "references", "academic")


def is_placeholder_key(value: str | None) -> bool:
    if not value:
        return True
    v = value.strip()
    return not v or "Your" in v or "your" in v or v.endswith("Here")


def convert_pdf_to_docx(pdf_path: Path, output_docx: Path) -> Path:
    """Convert a source PDF resume into an editable DOCX using pdf2docx."""
    try:
        from pdf2docx import Converter  # type: ignore[import-not-found]
    except ImportError as exc:
        raise RuntimeError("pdf2docx is required to parse PDF resumes. Run `pip install -r requirements.txt`.") from exc

    output_docx.parent.mkdir(parents=True, exist_ok=True)
    cv = Converter(str(pdf_path))
    try:
        cv.convert(str(output_docx))
    finally:
        cv.close()
    return output_docx


def _is_heading_paragraph(paragraph, candidates: tuple[str, ...]) -> bool:
    text = " ".join(paragraph.text.split()).strip().rstrip(":").lower()
    if not text or len(text) > 60:
        return False
    return any(text == c or text.startswith(c) for c in candidates)


def _is_any_section_header(paragraph) -> bool:
    style_name = (paragraph.style.name or "").lower() if paragraph.style else ""
    text = " ".join(paragraph.text.split()).strip()
    if not text:
        return False
    if "heading" in style_name and len(text) <= 60:
        return True
    all_headers = SUMMARY_HEADERS + SKILLS_HEADERS + EXPERIENCE_HEADERS + END_EXPERIENCE_HEADERS
    return _is_heading_paragraph(paragraph, all_headers)


def extract_resume_structure(doc: DocxDocument) -> dict[str, Any]:
    """Extract summary paragraphs, project experience paragraphs, and skills entries with indices."""
    summary_items: list[tuple[int, str]] = []
    experience_items: list[tuple[int, str]] = []
    skill_paragraphs: list[tuple[int, str]] = []
    skill_table_cells: list[tuple[int, int, int, str]] = []

    section: str | None = None
    for idx, para in enumerate(doc.paragraphs):
        raw_text = " ".join(para.text.split()).strip()
        if _is_heading_paragraph(para, SUMMARY_HEADERS):
            section = "summary"
            continue
        if _is_heading_paragraph(para, SKILLS_HEADERS):
            section = "skills"
            continue
        if _is_heading_paragraph(para, EXPERIENCE_HEADERS):
            section = "experience"
            continue
        if _is_heading_paragraph(para, END_EXPERIENCE_HEADERS):
            section = None
            continue
        if not raw_text:
            continue

        if section == "summary":
            summary_items.append((idx, raw_text))
        elif section == "skills":
            skill_paragraphs.append((idx, raw_text))
        elif section == "experience":
            experience_items.append((idx, raw_text))

    # Extract skills tables (commonly 2-column category/skills tables)
    for t_idx, table in enumerate(doc.tables):
        for r_idx, row in enumerate(table.rows):
            for c_idx, cell in enumerate(row.cells):
                cell_text = " ".join(cell.text.split()).strip()
                if cell_text and (c_idx > 0 or len(row.cells) == 1):
                    skill_table_cells.append((t_idx, r_idx, c_idx, cell_text))

    skills_texts = [text for _, text in skill_paragraphs] or [text for _, _, _, text in skill_table_cells]

    return {
        "summary_items": summary_items,
        "experience_items": experience_items,
        "skill_paragraphs": skill_paragraphs,
        "skill_table_cells": skill_table_cells,
        "summary_texts": [t for _, t in summary_items],
        "experience_texts": [t for _, t in experience_items],
        "skills_texts": skills_texts,
    }


def _extract_json_object(raw_text: str) -> dict[str, Any]:
    """Parse JSON from an LLM response, stripping optional markdown fences."""
    cleaned = raw_text.strip()
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned)
        cleaned = re.sub(r"\s*```$", "", cleaned)
    start = cleaned.find("{")
    end = cleaned.rfind("}")
    if start != -1 and end != -1 and end > start:
        cleaned = cleaned[start : end + 1]
    return json.loads(cleaned)


def _clean_env_val(name: str, default: str = "") -> str:
    return os.getenv(name, default).strip().strip('"').strip("'")


def _discover_gemini_aistudio_models(api_key: str) -> list[str]:
    try:
        resp = requests.get(
            f"https://generativelanguage.googleapis.com/v1beta/models?key={api_key}",
            timeout=15,
        )
        if not resp.ok:
            return []
        models = resp.json().get("models", [])
        candidates = [
            m["name"].split("/")[-1]
            for m in models
            if "generateContent" in m.get("supportedGenerationMethods", [])
            and "gemini" in m.get("name", "").lower()
            and "embedding" not in m.get("name", "").lower()
        ]
        # Prefer flash models first
        candidates.sort(key=lambda m: (0 if "flash" in m else 1, m), reverse=False)
        return candidates[:6]
    except Exception:
        return []


def _call_gemini(prompt: str) -> dict[str, Any] | None:
    api_key = _clean_env_val("GEMINI_API_KEY")
    configured_model = _clean_env_val("GEMINI_MODEL", "gemini-2.5-flash") or "gemini-2.5-flash"
    if is_placeholder_key(api_key):
        return None

    candidate_models = list(
        dict.fromkeys(
            [
                configured_model,
                "gemini-2.5-flash",
                "gemini-2.5-flash-lite",
                "gemini-3.5-flash",
                "gemini-2.0-flash",
            ]
        )
    )

    is_vertex_express = api_key.startswith("AQ.")
    last_error: Exception | None = None

    # 1) Use google-genai SDK when Vertex Express key (AQ.*) or SDK is available
    try:
        from google import genai
        from google.genai import types

        client = genai.Client(vertexai=True, api_key=api_key) if is_vertex_express else genai.Client(api_key=api_key)
        for model_name in candidate_models:
            try:
                response = client.models.generate_content(
                    model=model_name,
                    contents=prompt,
                    config=types.GenerateContentConfig(
                        temperature=0.35,
                        response_mime_type="application/json",
                    ),
                )
                if response and getattr(response, "text", None):
                    return _extract_json_object(response.text)
            except Exception as sdk_exc:
                last_error = sdk_exc
                if "404" in str(sdk_exc) or "NOT_FOUND" in str(sdk_exc).upper():
                    continue
                break
    except ImportError:
        pass
    except Exception as exc:
        last_error = exc

    # 2) REST fallback (aiplatform for AQ.* Vertex Express, generativelanguage for AIza* AI Studio)
    if not is_vertex_express:
        discovered = _discover_gemini_aistudio_models(api_key)
        for dm in discovered:
            if dm not in candidate_models:
                candidate_models.append(dm)

    for model_name in candidate_models:
        if is_vertex_express:
            url = (
                f"https://aiplatform.googleapis.com/v1/publishers/google/models/"
                f"{model_name}:generateContent?key={api_key}"
            )
        else:
            url = f"https://generativelanguage.googleapis.com/v1beta/models/{model_name}:generateContent?key={api_key}"

        payload = {
            "contents": [{"role": "user", "parts": [{"text": prompt}]}],
            "generationConfig": {
                "temperature": 0.35,
                "responseMimeType": "application/json",
            },
        }
        resp = requests.post(url, json=payload, timeout=45)
        if resp.ok:
            data = resp.json()
            text = data["candidates"][0]["content"]["parts"][0]["text"]
            return _extract_json_object(text)
        last_error = RuntimeError(f"{resp.status_code} for {model_name}: {resp.text[:220]}")
        if resp.status_code != 404:
            break

    if last_error is not None:
        raise last_error
    return None


def _call_openai_compatible(
    url: str,
    api_key: str,
    model: str,
    prompt: str,
    extra_headers: dict[str, str] | None = None,
    use_json_mode: bool = True,
) -> dict[str, Any]:
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
    }
    if extra_headers:
        headers.update(extra_headers)
    payload: dict[str, Any] = {
        "model": model,
        "temperature": 0.35,
        "messages": [
            {"role": "system", "content": "You are an expert technical resume writer. Return valid JSON only."},
            {"role": "user", "content": prompt},
        ],
    }
    if use_json_mode:
        payload["response_format"] = {"type": "json_object"}

    resp = requests.post(url, headers=headers, json=payload, timeout=45)
    if not resp.ok:
        raise requests.HTTPError(
            f"{resp.status_code} ({model}): {resp.text[:240]}",
            response=resp,
        )
    data = resp.json()
    content = data["choices"][0]["message"]["content"]
    return _extract_json_object(content)


def _discover_groq_models(api_key: str) -> list[str]:
    try:
        resp = requests.get(
            "https://api.groq.com/openai/v1/models",
            headers={"Authorization": f"Bearer {api_key}"},
            timeout=15,
        )
        if not resp.ok:
            return []
        ids = [m["id"] for m in resp.json().get("data", []) if isinstance(m, dict) and m.get("id")]
        return [
            mid
            for mid in ids
            if not any(bad in mid.lower() for bad in ("whisper", "guard", "tts", "safeguard"))
        ][:6]
    except Exception:
        return []


def _call_groq(prompt: str) -> dict[str, Any] | None:
    api_key = _clean_env_val("GROQ_API_KEY")
    configured = _clean_env_val("GROQ_MODEL", "llama-3.1-8b-instant") or "llama-3.1-8b-instant"
    if is_placeholder_key(api_key):
        return None

    models = list(dict.fromkeys([configured, "llama-3.1-8b-instant", "openai/gpt-oss-120b", "llama-3.3-70b-versatile"]))
    for discovered in _discover_groq_models(api_key):
        if discovered not in models:
            models.append(discovered)

    last_exc: Exception | None = None
    for model_name in models:
        try:
            return _call_openai_compatible(
                "https://api.groq.com/openai/v1/chat/completions",
                api_key,
                model_name,
                prompt,
            )
        except Exception as exc:
            last_exc = exc
            if "404" in str(exc) or "model" in str(exc).lower():
                continue
            raise
    if last_exc is not None:
        raise last_exc
    return None


def _discover_openrouter_free_models(api_key: str) -> list[str]:
    try:
        resp = requests.get(
            "https://openrouter.ai/api/v1/models",
            headers={"Authorization": f"Bearer {api_key}"},
            timeout=15,
        )
        if not resp.ok:
            return []
        models = [
            m["id"]
            for m in resp.json().get("data", [])
            if isinstance(m, dict) and str(m.get("id", "")).endswith(":free")
        ]
        return models[:5]
    except Exception:
        return []


def _call_openrouter(prompt: str) -> dict[str, Any] | None:
    api_key = _clean_env_val("OPENROUTER_API_KEY")
    configured = _clean_env_val("OPENROUTER_MODEL", "openrouter/free") or "openrouter/free"
    if is_placeholder_key(api_key):
        return None

    models = list(dict.fromkeys([configured, "openrouter/free"]))
    for discovered in _discover_openrouter_free_models(api_key):
        if discovered not in models:
            models.append(discovered)

    headers = {"HTTP-Referer": "https://localhost", "X-Title": "C2C Outreach Automation"}
    last_exc: Exception | None = None
    for model_name in models:
        for json_mode in (True, False):
            try:
                return _call_openai_compatible(
                    "https://openrouter.ai/api/v1/chat/completions",
                    api_key,
                    model_name,
                    prompt,
                    extra_headers=headers,
                    use_json_mode=json_mode,
                )
            except Exception as exc:
                last_exc = exc
                if not json_mode:
                    break
    if last_exc is not None:
        raise last_exc
    return None


def _deterministic_fallback_tailor(
    summary_texts: list[str],
    experience_texts: list[str],
    skills_texts: list[str],
    job_description: str,
) -> dict[str, list[str]]:
    """Fallback alignment when external LLM API keys are absent or unavailable."""
    jd_lower = job_description.lower()
    matched_kw = [kw for kw in JD_KEYWORDS if re.search(rf"(?<![a-z0-9]){re.escape(kw.lower())}(?![a-z0-9])", jd_lower)]
    top_kw = matched_kw[:5]

    rewritten_summary = list(summary_texts)
    if rewritten_summary and top_kw:
        kw_phrase = ", ".join(top_kw[:3])
        if kw_phrase.lower() not in rewritten_summary[0].lower():
            rewritten_summary[0] = f"{rewritten_summary[0].rstrip('.')} with proven expertise in {kw_phrase}."

    rewritten_skills = list(skills_texts)
    if rewritten_skills and top_kw:
        missing = [k for k in top_kw if k.lower() not in rewritten_skills[0].lower()]
        if missing:
            rewritten_skills[0] = f"{rewritten_skills[0]}, {', '.join(missing[:3])}"

    return {
        "rewritten_summary": rewritten_summary,
        "rewritten_paragraphs": list(experience_texts),
        "rewritten_skills": rewritten_skills,
    }


def tailor_resume_with_llm(
    summary_texts: list[str],
    experience_texts: list[str],
    skills_texts: list[str],
    job_description: str,
    role: str = "",
) -> dict[str, list[str]]:
    """Call Gemini (primary) -> Groq -> OpenRouter to tailor resume sections as structured JSON."""
    load_dotenv(ENV_FILE, override=True)
    prompt = (
        f"Target Role: {role}\n"
        f"Job Description:\n{job_description[:4000]}\n\n"
        "Rewrite the candidate resume arrays below to align strongly with the Job Description. "
        "Weave key JD technologies naturally 2 to 3 times per project while strictly preserving historical "
        "project titles, company names, dates, and truthful context. Keep exact array lengths.\n\n"
        f"Input JSON:\n{json.dumps({'summary': summary_texts, 'paragraphs': experience_texts, 'skills': skills_texts}, indent=2)}\n\n"
        "Return ONLY a JSON object with exact keys:\n"
        '{"rewritten_summary": [...], "rewritten_paragraphs": [...], "rewritten_skills": [...]}'
    )

    for provider_name, fn in (("Gemini", _call_gemini), ("Groq", _call_groq), ("OpenRouter", _call_openrouter)):
        try:
            result = fn(prompt)
            if (
                isinstance(result, dict)
                and isinstance(result.get("rewritten_summary"), list)
                and isinstance(result.get("rewritten_paragraphs"), list)
                and isinstance(result.get("rewritten_skills"), list)
            ):
                return result
        except Exception as exc:
            print(f"[Customizer] {provider_name} tailoring failed ({exc}); trying next fallback...")

    return _deterministic_fallback_tailor(summary_texts, experience_texts, skills_texts, job_description)


def _rewrite_paragraph_preserving_style(paragraph, new_text: str) -> None:
    """Overwrite paragraph text while preserving the primary run's font, size, color, and style."""
    if not paragraph.runs:
        paragraph.text = new_text
        return

    # Keep formatting of the first non-empty run (or run[0])
    primary_run = next((r for r in paragraph.runs if r.text.strip()), paragraph.runs[0])
    if primary_run is not paragraph.runs[0]:
        # Copy formatting attributes onto runs[0]
        r0 = paragraph.runs[0]
        r0.bold = primary_run.bold
        r0.italic = primary_run.italic
        r0.underline = primary_run.underline
        r0.font.name = primary_run.font.name
        r0.font.size = primary_run.font.size
        if primary_run.font.color and primary_run.font.color.rgb:
            r0.font.color.rgb = primary_run.font.color.rgb

    paragraph.runs[0].text = new_text
    for extra_run in paragraph.runs[1:]:
        extra_run.text = ""


def _clean_consecutive_blank_paragraphs(doc: DocxDocument) -> None:
    """Remove duplicate consecutive empty paragraphs without touching section headers."""
    prev_blank = False
    for para in list(doc.paragraphs):
        is_blank = not para.text.strip()
        if is_blank and prev_blank:
            p_elem = para._element
            p_elem.getparent().remove(p_elem)
        else:
            prev_blank = is_blank


def apply_rewrites_preserving_style(
    doc: DocxDocument,
    structure: dict[str, Any],
    rewrites: dict[str, list[str]],
) -> DocxDocument:
    """Apply rewritten summary, experience, and skills back into DOCX nodes run-by-run."""
    summary_items = structure["summary_items"]
    for (p_idx, _), new_val in zip(summary_items, rewrites.get("rewritten_summary", [])):
        if new_val and p_idx < len(doc.paragraphs):
            _rewrite_paragraph_preserving_style(doc.paragraphs[p_idx], str(new_val))

    exp_items = structure["experience_items"]
    for (p_idx, orig_val), new_val in zip(exp_items, rewrites.get("rewritten_paragraphs", [])):
        if new_val and p_idx < len(doc.paragraphs):
            # Avoid overwriting bold project header lines with empty text
            _rewrite_paragraph_preserving_style(doc.paragraphs[p_idx], str(new_val))

    skill_paras = structure["skill_paragraphs"]
    if skill_paras:
        for (p_idx, _), new_val in zip(skill_paras, rewrites.get("rewritten_skills", [])):
            if new_val and p_idx < len(doc.paragraphs):
                _rewrite_paragraph_preserving_style(doc.paragraphs[p_idx], str(new_val))
    else:
        skill_cells = structure["skill_table_cells"]
        for (t_idx, r_idx, c_idx, _), new_val in zip(skill_cells, rewrites.get("rewritten_skills", [])):
            if new_val:
                cell = doc.tables[t_idx].rows[r_idx].cells[c_idx]
                if cell.paragraphs:
                    _rewrite_paragraph_preserving_style(cell.paragraphs[0], str(new_val))

    _clean_consecutive_blank_paragraphs(doc)
    return doc


def _kill_hung_winword() -> None:
    if os.name == "nt":
        subprocess.run(
            ["taskkill", "/f", "/im", "winword.exe"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
        )


def convert_docx_to_pdf(docx_path: Path, pdf_path: Path) -> Path:
    """Convert DOCX to PDF using docx2pdf under a file-based COM mutex lock."""
    try:
        from docx2pdf import convert as docx2pdf_convert  # type: ignore[import-not-found]
    except ImportError as exc:
        raise RuntimeError("docx2pdf is not installed. Run `pip install -r requirements.txt`.") from exc

    pdf_path.parent.mkdir(parents=True, exist_ok=True)
    with word_com_lock():
        pythoncom_mod = None
        try:
            import pythoncom  # type: ignore

            pythoncom.CoInitialize()
            pythoncom_mod = pythoncom
        except Exception:
            pythoncom_mod = None

        try:
            docx2pdf_convert(str(docx_path.resolve()), str(pdf_path.resolve()))
        except Exception as exc:
            _kill_hung_winword()
            raise RuntimeError(f"Word COM PDF conversion failed: {exc}") from exc
        finally:
            if pythoncom_mod is not None:
                try:
                    pythoncom_mod.CoUninitialize()
                except Exception:
                    pass

    return pdf_path


def resolve_source_resume(resume_candidates: list[str | Path]) -> Path:
    """Return the first existing resume path from candidate configuration."""
    for candidate in resume_candidates:
        p = Path(candidate)
        if p.exists():
            return p
    raise FileNotFoundError(f"No resume template found among: {resume_candidates}")


def customize_resume_document(
    source_resume: str | Path,
    job_description: str,
    candidate_name: str,
    role: str = "",
    output_dir: str | Path = SCRATCH_DIR,
    convert_to_pdf: bool = True,
) -> Path:
    """End-to-end resume customization returning customized PDF (or DOCX fallback)."""
    src = Path(source_resume)
    if not src.exists():
        raise FileNotFoundError(f"Source resume not found: {src}")

    out_dir = Path(output_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    safe_name = re.sub(r"[^A-Za-z0-9_-]+", "_", candidate_name).strip("_") or "Candidate"
    ts = int(time.time())

    if src.suffix.lower() == ".pdf":
        editable_docx = out_dir / f"{safe_name}_converted_{ts}.docx"
        convert_pdf_to_docx(src, editable_docx)
    else:
        editable_docx = src

    doc = Document(str(editable_docx))
    structure = extract_resume_structure(doc)

    rewrites = tailor_resume_with_llm(
        summary_texts=structure["summary_texts"],
        experience_texts=structure["experience_texts"],
        skills_texts=structure["skills_texts"],
        job_description=job_description,
        role=role,
    )
    apply_rewrites_preserving_style(doc, structure, rewrites)

    tailored_docx = out_dir / f"{safe_name}_Resume_{ts}.docx"
    doc.save(str(tailored_docx))

    if not convert_to_pdf:
        return tailored_docx

    tailored_pdf = out_dir / f"{safe_name}_Resume_{ts}.pdf"
    try:
        return convert_docx_to_pdf(tailored_docx, tailored_pdf)
    except Exception as exc:
        print(f"[Customizer] PDF conversion unavailable ({exc}); returning tailored DOCX {tailored_docx}")
        return tailored_docx
