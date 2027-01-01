#!/usr/bin/env python3
"""MCP server that lets an agent search Kibaru, the archive of ORTM news (Mali).

Three read-only tools over the public API. It never calls /api/ask or /api/chat, which run
a paid model on Kibaru's side.
"""
from __future__ import annotations

import re
from datetime import date
from typing import Annotated, Any

from client import KibaruClient, KibaruError
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations
from pydantic import Field
from relevance import core_terms, judge, subject_terms

PAGE = 60  # the most Kibaru gives per request
NEWS_PAGES = 3
TRANSCRIPT_CHARS = 12_000
FEW = 3

CAUTION = (
    "ORTM is Mali's state television: each item is what ORTM or its speaker said, not proof. Write it as "
    "'ORTM reported on <date> that ...' with the video link. The text is an automatic transcript, so check names "
    "and figures on the video. Words in square brackets are a note, not a quote: speech in Bambara is often left out, and "
    "a line marked 'Voix off (traduction)' is ORTM's French translation. The same event is often broadcast several "
    "times: that is one source, not several."
)

TRY_AGAIN = (
    "Few reports on the subject. Kibaru takes singular and plural as different words, so try the other form, or fewer words."
)

# "[Propos en bambara]" stands for words that nobody wrote down. "[SOUS-TITRE: ...]" does hold words.
_ONLY_A_NOTE = re.compile(r"(\[[^\]:]*\]\s*)+")

mcp = MCPServer("kibaru", instructions="Search Mali's ORTM television news from September 2020 on. " + CAUTION)
kibaru = KibaruClient()
READ_ONLY = ToolAnnotations(read_only_hint=True, open_world_hint=True)

Subject = Annotated[
    str,
    Field(
        description="2 to 4 concrete French words, such as 'engrais producteurs' or 'panneaux solaires'. Not a question. "
        "Kibaru does not treat singular and plural alike, so try both when little comes back."
    ),
]


@mcp.tool(annotations=READ_ONLY)
def search_reports(
    subject: Subject,
    date_from: Annotated[str, Field(description="First day, YYYY-MM-DD. Empty for the whole archive.")] = "",
    date_to: Annotated[str, Field(description="Last day, YYYY-MM-DD. Empty for up to now.")] = "",
    limit: Annotated[int, Field(ge=1, le=30)] = 10,
) -> dict[str, Any]:
    """Find ORTM news reports about a subject, best match first, with date and video link.

    Reports that only share a stray word are left out and counted in left_out. Each report says
    how it matched: "about" (the report is on the subject) or "mention" (one passage talks about
    it). missing_words lists the words of the subject that were not seen. Read a report in full
    with read_report before you rely on it. No result means that this archive showed nothing for
    these words, not that nothing happened.
    """
    terms = _terms(subject)
    start, end = _day(date_from), _day(date_to)
    kept, left_out, _ = _search(terms, start, end)
    kept.sort(key=lambda r: (len(r["missing_words"]), r["match"] != "about"))  # stable: keeps Kibaru's order
    return {
        "caution": CAUTION,
        "subject": subject,
        "from": start,
        "to": end,
        "found": len(kept),
        "left_out": left_out,
        "hint": TRY_AGAIN if sum(r["match"] == "about" for r in kept) < FEW else "",
        "reports": kept[:limit],
    }


@mcp.tool(annotations=READ_ONLY)
def whats_new(
    subject: Subject,
    since: Annotated[str, Field(description="First day to include, YYYY-MM-DD: the day of your last check.")],
    limit: Annotated[int, Field(ge=1, le=60)] = 20,
) -> dict[str, Any]:
    """List the ORTM reports on a subject broadcast since a day, newest first.

    Same filter as search_reports. archive_until is the newest broadcast that Kibaru holds: if it
    is older than today, the days after it are unknown, not empty. If complete is false, there may
    be more reports: use a more precise subject or a later day.
    """
    terms = _terms(subject)
    start = _day(since)
    if not start:
        raise ToolError("since is required, as YYYY-MM-DD.")
    kept, left_out, saw_all = _search(terms, start, pages=NEWS_PAGES)
    kept.sort(key=lambda r: r["date"], reverse=True)
    return {
        "caution": CAUTION,
        "subject": subject,
        "since": start,
        "archive_until": _call(kibaru.newest_broadcast),
        "found": len(kept),
        "complete": saw_all and len(kept) <= limit,
        "left_out": left_out,
        "hint": "" if kept else TRY_AGAIN,
        "reports": kept[:limit],
    }


@mcp.tool(annotations=READ_ONLY)
def read_report(
    report_id: Annotated[str, Field(description="The id of a report, exactly as a search returned it.")],
    from_second: Annotated[int, Field(ge=0, description="To read on: the next_second of the previous answer.")] = 0,
) -> dict[str, Any]:
    """Read the full transcript of one ORTM report, with its video link.

    Each line starts with its second in the video. To cite a line, put that second in video_at.
    "NOT TRANSCRIBED" marks a gap, often speech in Bambara: never quote it or guess what was said.
    seconds_not_transcribed adds up the gaps, so a high number means that much of the report is missing.
    """
    story = _call(kibaru.story, report_id.strip())
    lines: list[str] = []
    size = gaps = 0
    next_second = None
    for spoken in story["utterances"]:
        if spoken["start_sec"] < from_second:
            continue
        speaker = f"{spoken['speaker']}: " if spoken["speaker"] else ""
        text = spoken["text"]
        is_gap = bool(_ONLY_A_NOTE.fullmatch(text))
        line = f"[{spoken['start_sec']}] {speaker}{'NOT TRANSCRIBED ' if is_gap else ''}{text}"
        if lines and size + len(line) > TRANSCRIPT_CHARS:
            next_second = spoken["start_sec"]
            break
        lines.append(line)
        size += len(line)
        gaps += spoken["end_sec"] - spoken["start_sec"] if is_gap else 0
    return {
        "caution": CAUTION,
        "id": story["id"],
        "date": story["date"],
        "programme": story["series_label"],
        "title": story["title"],
        "summary": story["summary"],
        "video": story["watch_url"],
        "video_at": f"https://www.youtube.com/watch?v={story['video_id']}&t=<second>s",
        "people": story["people"],
        "on_screen": story["chyrons"][:10],
        "transcript": "\n".join(lines),
        "seconds_not_transcribed": gaps,
        "next_second": next_second,
    }


def _search(
    terms: dict[str, str], start: str, end: str = "", pages: int = 1
) -> tuple[list[dict[str, Any]], dict[str, Any], bool]:
    """Search, filter, and return (kept reports, what was left out, whether every result was seen).

    Kibaru wants every word in the report, so "prix engrais" misses the reports on fertiliser that
    never say "prix". A second search without the angles brings them back.
    """
    queries = [list(terms)]
    if core_terms(terms) != list(terms):
        queries.append(core_terms(terms))

    judged: dict[str, tuple[str, list[str], dict[str, Any]]] = {}
    saw_all = True
    for query in queries:
        seen = 0
        for number in range(pages):
            page = _call(kibaru.search, " ".join(terms[t] for t in query), start, end, PAGE, number * PAGE)
            seen += len(page["results"])
            for result in page["results"]:
                has_all = not page.get("broadened") and (result.get("match_source") or "").startswith("fts")
                match, missing = judge(result, terms, query if has_all else ())
                if judged.get(result["id"], ("off",))[0] == "off":
                    judged[result["id"]] = (match, missing, result)
            if len(page["results"]) < PAGE:
                break
        saw_all = saw_all and seen >= page["total"]

    kept = [_brief(r, match, [terms[t] for t in missing]) for match, missing, r in judged.values() if match != "off"]
    dropped = [r["title"] for match, _, r in judged.values() if match == "off"]
    return kept, {"count": len(dropped), "first_titles": dropped[:3]}, saw_all


def _brief(result: dict[str, Any], match: str, missing_words: list[str]) -> dict[str, Any]:
    return {
        "id": result["id"],
        "date": result["date"],
        "programme": result["series_label"],
        "title": result["title"],
        "summary": result["summary"],
        "excerpt": result["snippet"],
        "video": result["watch_url"],
        "match": match,
        "missing_words": missing_words,
    }


def _terms(subject: str) -> dict[str, str]:
    terms = subject_terms(subject)
    if not terms:
        raise ToolError("Give 2 to 4 concrete French words, such as 'engrais producteurs'.")
    return terms


def _day(value: str) -> str:
    # Kibaru compares dates as text, so "2026-6-1" or "juin" would quietly return the wrong days.
    if not value.strip():
        return ""
    try:
        return date.fromisoformat(value.strip()).isoformat()
    except ValueError:
        raise ToolError(f"'{value}' is not a date. Use YYYY-MM-DD.") from None


def _call(function: Any, *args: Any) -> Any:
    try:
        return function(*args)
    except KibaruError as exc:
        raise ToolError(str(exc)) from exc


def main() -> None:
    mcp.run()  # stdio


if __name__ == "__main__":
    main()
