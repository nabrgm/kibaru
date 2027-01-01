"""Decide which Kibaru results are really about a subject.

Why this exists: when no report holds every word, Kibaru's search falls back to "any of the
words", and its phonetic index also adds reports that share one word only. That suits a person
scanning a page, but an agent reads every line it gets: on December 30, 2026, "prix transport
commerçants" returned wrestling prizes and the army spot "au prix de nos vies".

The rules use only what /api/search returns, so they add no request.
"""
from __future__ import annotations

import re
import unicodedata
from collections.abc import Collection
from typing import Any

# Words that carry no subject. Short on purpose: an unknown word is treated as meaningful.
STOPWORDS = frozenset(
    "le la les un une des du de et ou en au aux est sont que qui quoi quel quelle quels quelles ce cet cette ces son sa "
    "ses leur leurs pour par sur dans avec sans chez vers entre ne pas plus comment pourquoi combien quand mali malien "
    "malienne maliens maliennes ortm reportage sujet the of in on for and to".split()
)

# Words that give an angle on a subject, not the subject itself, so a report may lack them.
# "prix engrais" is a search about engrais, and "prix" alone also means an award.
ANGLES = frozenset(
    "prix cout tarif hausse baisse flambee penurie manque acces besoin probleme marche secteur filiere projet programme "
    "situation impact entreprise jeune femme population energie centre service".split()
)

# Words that ORTM uses for the same thing: a report on "coupures" counts for "délestage".
SAME_SUBJECT = (
    {"delestage", "coupure", "electricite", "electrique", "electrification", "edm"},
    {"carburant", "essence", "gasoil", "hydrocarbure", "petrolier"},
    {"medicament", "pharmacie", "pharmaceutique"},
    {"faux", "fausse", "contrefait", "contrefacon", "prohibe", "illicite"},
    {"salaire", "remuneration", "smig"},
)

# Openings, headlines and spots: they name many subjects and report on none.
_NOT_A_REPORT = re.compile(r"\b(generique|sommaire|spots?|grands titres|fin du journal|hommage aux militaires)\b")


def fold(text: str) -> str:
    """Lower case, no accents."""
    decomposed = unicodedata.normalize("NFKD", text or "")
    return "".join(ch for ch in decomposed if not unicodedata.combining(ch)).casefold()


def singular(word: str) -> str:
    """Rough French singular. It only has to give the same answer on both sides."""
    if len(word) > 5 and word.endswith("aux") and not word.endswith("eaux"):
        return word[:-3] + "al"
    return word[:-1] if len(word) > 4 and word[-1] in "sx" else word


def words(text: str) -> list[str]:
    return [singular(w) for w in re.findall(r"[a-z0-9]+", fold(text))]


def _accepted(term: str) -> set[str]:
    return next((group for group in SAME_SUBJECT if term in group), {term})


def subject_terms(subject: str) -> dict[str, str]:
    """The words to look for, as {comparable form: word as typed}. Two words for the same thing
    count once, and a year is left to the dates."""
    terms: dict[str, str] = {}
    for typed in re.findall(r"\w+", subject):
        word = "".join(words(typed))
        if len(word) < 2 or word in STOPWORDS or re.fullmatch(r"20\d\d", word):
            continue
        if not any(word in _accepted(t) for t in terms):
            terms[word] = typed
    return terms


def has_term(term: str, text_words: set[str]) -> bool:
    # From 5 letters on, the start of a word is enough: "commerçant" finds "commerçantes".
    return any(w == t or (len(t) >= 5 and w.startswith(t)) for t in _accepted(term) for w in text_words)


def core_terms(terms: Collection[str]) -> list[str]:
    """The subject without its angles, or everything when there are only angles."""
    return [t for t in terms if t not in ANGLES] or list(terms)


def judge(result: dict[str, Any], terms: Collection[str], in_report: Collection[str] = ()) -> tuple[str, list[str]]:
    """Return (match, missing terms) for one search result.

    in_report holds the terms that Kibaru found somewhere in the report, even if what it returns
    doesn't show them.

    "about":   the title, summary or topics hold the subject's words. One may be missing when the
               subject has 3 or more, or when Kibaru also matched the report by meaning.
    "mention": the report is about something else, but one passage holds the words together (all
               of them, or all but one from 3 up). Prices and figures often sit there.
    "off":     anything else, for the caller to drop.
    """
    if not terms or _NOT_A_REPORT.search(fold(result.get("title") or "")):
        return "off", list(terms)
    headline = set(words(" ".join([result.get("title") or "", result.get("summary") or "", *(result.get("topics") or [])])))
    passage = set(words(result.get("snippet") or ""))
    missing = [t for t in terms if t not in in_report and not has_term(t, headline | passage)]

    core = core_terms(terms)
    core_in_headline = sum(has_term(t, headline) for t in core)
    core_missing = sum(t in missing for t in core)
    by_meaning = result.get("match_source") in {"semantic", "hybrid"}
    may_miss = 1 if len(core) >= 3 or by_meaning else 0
    if core_in_headline and core_in_headline * 2 >= len(core) and core_missing <= may_miss:
        return "about", missing

    # Kibaru shortens the excerpt around one word, so an angle it found may be just outside it.
    in_passage = sum(has_term(t, passage) or (t in ANGLES and t in in_report) for t in terms)
    core_in_passage = any(has_term(t, passage) for t in core)
    if core_in_passage and in_passage >= 2 and in_passage >= len(terms) - (1 if len(terms) >= 3 else 0):
        return "mention", missing
    return "off", missing
