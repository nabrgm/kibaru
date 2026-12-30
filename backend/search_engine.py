"""Standalone ORTM broadcast search engine.

Works 100% offline with zero API keys (SQLite FTS5 + Malian phonetic entity ledger
+ deterministic recency/quote/date parser + civic intent expansion).
When GEMINI_API_KEY is configured locally, automatically enables hybrid vector
search over precomputed int8 embeddings (gemini-embedding-2, 768 dims).
"""
from __future__ import annotations

import collections
import contextlib
import json
import logging
import os
import re
import sqlite3
import threading
import time
import unicodedata
from pathlib import Path
from typing import Any

logger = logging.getLogger("ortm_search.engine")

EMBED_MODEL = "gemini-embedding-2"
EMBED_DIM = 768
SYNTHESIS_MODEL = os.environ.get("ORTM_SYNTHESIS_MODEL", "gemini-3.5-flash-lite")

SERIES_LABELS: dict[str, str] = {
    "jt_20h": "JT 20h",
    "jt_13h": "JT 13h",
    "jt_19h30": "JT 19h30",
    "fama": "FAMa",
    "defense_citoyenne": "Défense Citoyenne",
    "conseil_ministres": "Conseil des Ministres",
    "mali_kura_fr": "Mali Kura",
    "aes_actu": "AES Actu",
    "invite_semaine": "L'Invité de la Semaine",
    "questions_actualite": "Questions d'Actualité",
}

_FR_STOPWORDS = {
    "le", "la", "les", "un", "une", "des", "du", "de", "d", "et", "ou", "en",
    "au", "aux", "a", "est", "sont", "qui", "que", "quoi", "quel", "quelle",
    "quels", "quelles", "ce", "cet", "cette", "ces", "il", "elle", "ils", "elles",
    "son", "sa", "ses", "leur", "leurs", "pour", "par", "sur", "dans", "avec",
    "sans", "chez", "vers", "entre", "ne", "pas", "plus", "ete", "avoir", "etre",
    "fait", "ont", "combien", "comment", "pourquoi", "quand", "ou", "mali",
    "malien", "malienne", "tous", "toutes", "tout", "selon", "sur", "ortm", "ortm1",
    "jt", "tv", "journal", "televise", "edition", "reportage", "sujet", "dit",
    "parle", "parler", "parlant", "fois", "the", "was", "when", "last", "time",
    "about", "said", "what", "who", "did", "has", "have", "from", "with", "that",
    "this", "for", "and", "in", "on", "of", "to", "is", "are", "been", "being",
    "dernier", "derniers", "derniere", "dernieres", "recent", "recente", "recents",
    "recentes", "latest", "newest", "actuel", "actuelle", "aujourdhui", "nouvelles",
    "estce", "cest", "qu", "l", "n", "s", "c", "j", "m", "t", "y",
}

_RECENCY_RE = re.compile(
    r"\b(dernier|derniers|derni[èe]re|derni[èe]res|plus\s+r[ée]cents?|r[ée]cents?|r[ée]centes?|"
    r"last\s+time|latest|most\s+recent|newest|recent|d['’]aujourd['’]?hui|actuel(?:le)?s?)\b",
    re.IGNORECASE,
)

_CONVERSATIONAL_PREFIX_RE = re.compile(
    r"(?i)\b("
    r"quand\s+est[-\s]?ce\s+que|quand\s+est[-\s]?ce\s+qu['’]|"
    r"c['’]?est\s+quand\s+(?:la\s+derni[èe]re\s+fois\s+qu[e'’])?|"
    r"la\s+derni[èe]re\s+fois\s+qu[e'’]|derni[èe]re\s+fois\s+qu[e'’]|"
    r"when\s+was\s+the\s+last\s+time|when\s+did|last\s+time|"
    r"a[-\s]?t[-\s]?il\s+parl[ée]\s+de|a[-\s]?t[-\s]?elle\s+parl[ée]\s+de|"
    r"a\s+parl[ée]\s+de|ont\s+parl[ée]\s+de|a\s+dit\s+que|a\s+dit|parle\s+de|"
    r"est[-\s]?ce\s+que|est[-\s]?ce\s+qu['’]|"
    r"montre[-\s]?moi|trouve[-\s]?moi|cherche[-\s]?moi|dis[-\s]?moi|"
    r"talked\s+about|spoke\s+about|mentioned"
    r")\b"
)

_SYNTHESIS_HINT_RE = re.compile(
    r"(?i)\b(quand\s+est[-\s]?ce|when\s+was|promesse|promise|engag[ée]|bilan|"
    r"compar|pourquoi|why|comment|how|r[ée]sum|synth[èe]se|expliqu)\b"
)

_QUOTE_RE = re.compile(r'["«“]([^"»”]{2,140})["»”]')
_YEAR_RE = re.compile(r"\b(202[0-9])\b")
_YEAR_MONTH_RE = re.compile(r"\b(202[0-9])-(0[1-9]|1[0-2])\b")

_FR_MONTHS = {
    "janvier": "01", "fevrier": "02", "mars": "03", "avril": "04",
    "mai": "05", "juin": "06", "juillet": "07", "aout": "08",
    "septembre": "09", "octobre": "10", "novembre": "11", "decembre": "12",
    "january": "01", "february": "02", "march": "03", "april": "04",
    "may": "05", "june": "06", "july": "07", "august": "08",
    "september": "09", "october": "10", "november": "11", "december": "12",
}

# Deterministic civic concept expansion for non-LLM queries (FTS5 OR groups).
_CIVIC_SYNONYMS: dict[str, list[str]] = {
    "promesse": ["promesse", "promet*", "engagement*", "s'engage*", "annonce*", "chantier", "inauguration"],
    "promesses": ["promesse", "promesses", "promet*", "engagement*", "annonce*", "chantier"],
    "promise": ["promesse", "promet*", "engagement*", "annonce*"],
    "coupure": ["coupure", "delestage", "edm", "electricite", "centrale", "courant"],
    "coupures": ["coupure", "coupures", "delestage", "edm", "electricite", "centrale"],
    "delestage": ["delestage", "coupure", "edm", "electricite", "energie", "centrale"],
    "electricite": ["electricite", "delestage", "edm", "energie", "centrale", "solaire"],
    "courant": ["courant", "delestage", "edm", "electricite", "coupure"],
    "carburant": ["carburant", "hydrocarbure*", "essence", "gasoil", "station", "penurie"],
    "essence": ["essence", "carburant", "hydrocarbure*", "gasoil", "penurie"],
    "greve": ["greve", "preavis", "syndicat", "debrayage", "revendication*"],
    "salaire": ["salaire*", "remuneration", "smig", "paiement", "arrieres"],
    "route": ["route*", "bitum*", "infrastructure*", "pont", "travaux", "echangeur"],
    "orpaillage": ["orpaillage", "or", "minier*", "mine", "dragage", "site"],
    "election": ["election*", "electoral*", "scrutin", "vote", "referendum"],
    "ecole": ["ecole*", "scolaire*", "education", "rentree", "enseignant*", "universite"],
}

_UTT_LINE_RE = re.compile(r"^\[(\d+(?:\.\d+)?)\s*-\s*(\d+(?:\.\d+)?)\]\s*(?:([^:\n]{1,50}):\s*)?(.*)$")
_STRIP_BRACKETS_RE = re.compile(r"\[\d+(?:\.\d+)?\s*-\s*\d+(?:\.\d+)?\]\s*")
_NON_WORD_RE = re.compile(r"[^\w\s]", re.UNICODE)


def strip_accents(text: str) -> str:
    nfkd = unicodedata.normalize("NFKD", text or "")
    return "".join(ch for ch in nfkd if not unicodedata.combining(ch))


def fold_ascii(text: str) -> str:
    return strip_accents(text).casefold()


def norm_entity(s: str) -> str:
    f = fold_ascii(s)
    return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9\s]", " ", f)).strip()


def phonetic_key_mali(text: str) -> str:
    """West African French phonetic skeleton matching ortm_entity_ledger."""
    s = strip_accents(text).lower()
    s = re.sub(r"[^a-z0-9\s]", " ", s)
    s = re.sub(r"\s+", "", s)
    if not s:
        return ""
    s = s.replace("ou", "u")
    s = re.sub(r"dj|di(?=[aeiou])", "j", s)
    s = s.replace("tch", "ch")
    s = s.replace("ph", "f")
    s = s.replace("th", "t")
    s = re.sub(r"ck|qu|q", "k", s)
    s = re.sub(r"c(?=[eiy])", "s", s)
    s = s.replace("c", "k")
    s = s.replace("y", "i")
    s = re.sub(r"tz|ts", "z", s)
    s = s.replace("h", "")
    s = re.sub(r"([a-z0-9])\1+", r"\1", s)
    return s


def _safe_json_list(raw: Any) -> list[str]:
    if not raw:
        return []
    if isinstance(raw, list):
        return [str(x).strip() for x in raw if str(x).strip()]
    try:
        val = json.loads(raw)
        if isinstance(val, list):
            return [str(x).strip() for x in val if str(x).strip()]
    except Exception:
        pass
    return []


def _clean_chyrons(raw: Any) -> list[str]:
    """Extract readable chyron text strings from JSON lists of strings or dicts."""
    import ast

    items: list[Any] = []
    if isinstance(raw, list):
        items = raw
    elif isinstance(raw, str) and raw.strip():
        try:
            parsed = json.loads(raw)
            if isinstance(parsed, list):
                items = parsed
        except Exception:
            return []

    out: list[str] = []
    seen: set[str] = set()
    for it in items:
        text = ""
        if isinstance(it, dict):
            text = str(it.get("raw_text") or it.get("text") or it.get("label") or "").strip()
        elif isinstance(it, str):
            s = it.strip()
            if s.startswith("{") and ("raw_text" in s or "text" in s or "chyron_type" in s):
                try:
                    d = ast.literal_eval(s)
                    if isinstance(d, dict):
                        text = str(d.get("raw_text") or d.get("text") or d.get("label") or "").strip()
                except Exception:
                    text = ""
            else:
                text = s
        text = re.sub(r"\s+", " ", text).strip()
        if not text or len(text) < 3 or len(text) > 120:
            continue
        key = fold_ascii(text)
        if key not in seen:
            seen.add(key)
            out.append(text)
    return out


def _format_ts(sec: int) -> str:
    sec = max(0, int(sec))
    h, rem = divmod(sec, 3600)
    m, s = divmod(rem, 60)
    if h > 0:
        return f"{h}:{m:02d}:{s:02d}"
    return f"{m:02d}:{s:02d}"


def _clean_fts_token(tok: str) -> str:
    return re.sub(r"[^a-zA-Z0-9\u00C0-\u017F]", "", tok).strip()


def _parse_utterances(transcript: str, fallback_start: int = 0) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    if not transcript:
        return out
    for raw_line in transcript.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        m = _UTT_LINE_RE.match(line)
        if m:
            s_sec = int(round(float(m.group(1))))
            e_sec = max(s_sec, int(round(float(m.group(2)))))
            speaker = (m.group(3) or "").strip()
            text = (m.group(4) or "").strip()
            if text:
                out.append({
                    "start_sec": s_sec,
                    "end_sec": e_sec,
                    "timecode": _format_ts(s_sec),
                    "speaker": speaker,
                    "text": text,
                })
        else:
            if out:
                out[-1]["text"] = (out[-1]["text"] + " " + line).strip()
            else:
                out.append({
                    "start_sec": int(fallback_start or 0),
                    "end_sec": int(fallback_start or 0),
                    "timecode": _format_ts(int(fallback_start or 0)),
                    "speaker": "",
                    "text": line,
                })
    return out


class ORTMSearchEngine:
    """Thread-safe, read-only SQLite FTS5 + entity ledger + optional vector search."""

    def __init__(self, sqlite_path: Path, gazetteer_path: Path | None = None) -> None:
        self.sqlite_path = Path(sqlite_path)
        self.gazetteer_path = Path(gazetteer_path) if gazetteer_path else None
        self._lock = threading.RLock()
        self._local = threading.local()

        # Optional int8 embedding matrix (loaded lazily if GEMINI_API_KEY is present)
        self._emb_loaded = False
        self._emb_i8: np.ndarray | None = None
        self._emb_scales: np.ndarray | None = None
        self._emb_ids: list[str] = []
        self._emb_lock = threading.Lock()
        self._q_emb_cache: collections.OrderedDict[str, np.ndarray] = collections.OrderedDict()
        self._q_emb_cache_lock = threading.Lock()
        self._genai_client: Any = None

        self._stats_cache: dict[str, Any] | None = None
        self._alias_map: dict[str, list[str]] = {}
        self._load_gazetteer()

    def _load_gazetteer(self) -> None:
        if not self.gazetteer_path or not self.gazetteer_path.exists():
            return
        try:
            data = json.loads(self.gazetteer_path.read_text(encoding="utf-8"))
            variants = data.get("ortm30_observed_asr_variants") or {}
            if isinstance(variants, dict):
                for canon, alts in variants.items():
                    if isinstance(alts, list):
                        ck = fold_ascii(str(canon))
                        all_v = [str(canon)] + [str(a) for a in alts if isinstance(a, str)]
                        self._alias_map[ck] = all_v
                        for a in alts:
                            if isinstance(a, str) and len(a) >= 3:
                                self._alias_map.setdefault(fold_ascii(a), all_v)
        except Exception as exc:
            logger.warning("Failed to load gazetteer: %s", exc)

    def _conn(self) -> sqlite3.Connection:
        con: sqlite3.Connection | None = getattr(self._local, "con", None)
        path_used: str | None = getattr(self._local, "path", None)
        cur_path = str(self.sqlite_path)
        if con is not None and path_used == cur_path:
            return con
        if con is not None:
            with contextlib.suppress(Exception):
                con.close()
        con = sqlite3.connect(f"file:{cur_path}?mode=ro", uri=True, timeout=10.0, check_same_thread=False)
        con.row_factory = sqlite3.Row
        con.execute("PRAGMA query_only = ON;")
        con.execute("PRAGMA cache_size = -16384;")
        con.execute("PRAGMA mmap_size = 268435456;")
        self._local.con = con
        self._local.path = cur_path
        return con

    def swap_database(self, new_sqlite_path: Path) -> dict[str, Any]:
        """Atomically point engine to a freshly downloaded/replaced SQLite file."""
        with self._lock:
            self.sqlite_path = Path(new_sqlite_path)
            self._stats_cache = None
            with self._emb_lock:
                self._emb_loaded = False
                self._emb_i8 = None
                self._emb_scales = None
                self._emb_ids = []
            # Force reconnect on this thread (other threads auto-reconnect via path check)
            old = getattr(self._local, "con", None)
            if old is not None:
                with contextlib.suppress(Exception):
                    old.close()
                self._local.con = None
                self._local.path = None
            return self.get_stats(force=True)

    @property
    def semantic_enabled(self) -> bool:
        return (
            bool(os.environ.get("GEMINI_API_KEY", "").strip())
            and os.environ.get("DISABLE_AI", "") != "1"
        )

    @property
    def hosted_mode(self) -> bool:
        return os.environ.get("HOSTED_MODE", "0").strip() in {"1", "true", "yes"}

    @property
    def ai_enabled(self) -> bool:
        return (not self.hosted_mode) and self.semantic_enabled

    def is_ready(self) -> bool:
        return self.sqlite_path.exists() and self.sqlite_path.stat().st_size > 0

    def get_stats(self, *, force: bool = False) -> dict[str, Any]:
        if not self.is_ready():
            return {"ready": False, "story_count": 0, "broadcast_count": 0}
        with self._lock:
            if self._stats_cache and not force:
                return {
                    **self._stats_cache,
                    "hosted_mode": self.hosted_mode,
                    "semantic_enabled": self.semantic_enabled,
                    "ai_enabled": self.ai_enabled,
                }
            con = self._conn()
            story_count, broadcast_count = con.execute(
                "SELECT COUNT(*), COUNT(DISTINCT video_id) FROM ortm_stories"
            ).fetchone()
            min_date, max_date = con.execute(
                "SELECT MIN(date), MAX(date) FROM ortm_stories WHERE date GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]'"
            ).fetchone()
            series_rows = con.execute(
                "SELECT series, COUNT(*) AS cnt FROM ortm_stories GROUP BY series ORDER BY cnt DESC"
            ).fetchall()
            series_list = [
                {
                    "id": r["series"] or "other",
                    "label": SERIES_LABELS.get(r["series"] or "", (r["series"] or "Autre").replace("_", " ").title()),
                    "count": int(r["cnt"]),
                }
                for r in series_rows
                if r["series"]
            ]
            emb_count = 0
            try:
                emb_count = int(con.execute("SELECT COUNT(*) FROM ortm_embeddings_int8").fetchone()[0])
            except Exception:
                pass
            ledger_rows = 0
            try:
                ledger_rows = int(con.execute("SELECT COUNT(*) FROM ortm_entity_ledger").fetchone()[0])
            except Exception:
                pass

            self._stats_cache = {
                "ready": True,
                "story_count": int(story_count),
                "broadcast_count": int(broadcast_count),
                "min_date": min_date or "",
                "max_date": max_date or "",
                "embedding_count": emb_count,
                "ledger_rows": ledger_rows,
                "series": series_list,
            }
            return {
                **self._stats_cache,
                "hosted_mode": self.hosted_mode,
                "semantic_enabled": self.semantic_enabled,
                "ai_enabled": self.ai_enabled,
            }

    # --- Optional embedding vector layer (BYO GEMINI_API_KEY) ---

    def _ensure_embeddings_loaded(self) -> None:
        if self._emb_loaded or not self.semantic_enabled:
            return
        with self._emb_lock:
            if self._emb_loaded:
                return
            try:
                import numpy as np

                con = self._conn()
                rows = con.execute(
                    "SELECT id, vec_i8, scale FROM ortm_embeddings_int8 ORDER BY story_idx"
                ).fetchall()
                if not rows:
                    self._emb_loaded = True
                    return
                n = len(rows)
                mat = np.empty((n, EMBED_DIM), dtype=np.int8)
                scales = np.empty((n,), dtype=np.float32)
                ids: list[str] = []
                for i, r in enumerate(rows):
                    blob = r["vec_i8"]
                    if len(blob) != EMBED_DIM:
                        continue
                    mat[len(ids)] = np.frombuffer(blob, dtype=np.int8)
                    scales[len(ids)] = float(r["scale"])
                    ids.append(r["id"])
                k = len(ids)
                self._emb_i8 = mat[:k]
                self._emb_scales = scales[:k]
                self._emb_ids = ids
                self._emb_loaded = True
                logger.info("Loaded %d ORTM int8 embeddings into RAM", k)
            except Exception as exc:
                logger.warning("Could not load ortm_embeddings_int8: %s", exc)
                self._emb_loaded = True

    def _embed_query(self, raw_q: str) -> Any:
        if not self.semantic_enabled:
            return None
        self._ensure_embeddings_loaded()
        if self._emb_i8 is None or len(self._emb_ids) == 0:
            return None
        text = f"task: search result | query: {raw_q.strip()[:500]}"
        with self._q_emb_cache_lock:
            cached = self._q_emb_cache.get(text)
            if cached is not None:
                self._q_emb_cache.move_to_end(text)
                return cached
        try:
            import numpy as np
            from google import genai
            from google.genai import types as gtypes

            if self._genai_client is None:
                self._genai_client = genai.Client(api_key=os.environ["GEMINI_API_KEY"])
            resp = self._genai_client.models.embed_content(
                model=EMBED_MODEL,
                contents=gtypes.Content(parts=[gtypes.Part(text=text)]),
                config=gtypes.EmbedContentConfig(output_dimensionality=EMBED_DIM),
            )
            vec = np.asarray(resp.embeddings[0].values, dtype=np.float32)
            norm = float(np.linalg.norm(vec))
            if norm > 0:
                vec = vec / norm
            with self._q_emb_cache_lock:
                self._q_emb_cache[text] = vec
                while len(self._q_emb_cache) > 256:
                    self._q_emb_cache.popitem(last=False)
            return vec
        except Exception as exc:
            logger.warning("Optional query embedding failed (falling back to FTS5): %s", exc)
            return None

    def _vector_candidates(self, raw_q: str, top_k: int = 80) -> list[tuple[str, float]]:
        import numpy as np

        q_vec = self._embed_query(raw_q)
        if q_vec is None or self._emb_i8 is None or self._emb_scales is None:
            return []
        scores = (self._emb_i8.astype(np.float32) @ q_vec) * self._emb_scales
        n = len(scores)
        k = min(top_k, n)
        idx = np.argpartition(scores, -k)[-k:]
        idx = idx[np.argsort(scores[idx])[::-1]]
        return [(self._emb_ids[int(i)], float(scores[int(i)])) for i in idx if float(scores[int(i)]) > 0.25]

    # --- Deterministic zero-LLM query parsing ---

    def parse_query(self, raw_q: str) -> dict[str, Any]:
        q = (raw_q or "").strip()
        quotes = [m.group(1).strip() for m in _QUOTE_RE.finditer(q) if m.group(1).strip()]
        q_no_quotes = _QUOTE_RE.sub(" ", q)

        wants_recency = bool(_RECENCY_RE.search(q))
        is_synthesis_like = bool(_SYNTHESIS_HINT_RE.search(q))

        # Date cues embedded inside natural language query
        inferred_from = ""
        inferred_to = ""
        ym = _YEAR_MONTH_RE.search(q_no_quotes)
        if ym:
            y_s, m_s = ym.group(1), ym.group(2)
            inferred_from = f"{y_s}-{m_s}-01"
            inferred_to = f"{y_s}-{m_s}-31"
        else:
            q_fold = fold_ascii(q_no_quotes)
            yr_m = _YEAR_RE.search(q_fold)
            found_month = ""
            for name, mm in _FR_MONTHS.items():
                if re.search(rf"\b{name}\b", q_fold):
                    found_month = mm
                    break
            if yr_m and found_month:
                y_s = yr_m.group(1)
                inferred_from = f"{y_s}-{found_month}-01"
                inferred_to = f"{y_s}-{found_month}-31"
            elif yr_m and len(re.findall(r"\b[a-zA-ZÀ-ÿ]{3,}\b", q_no_quotes)) >= 2:
                # Only treat bare year as a soft hint when query also has topic terms
                y_s = yr_m.group(1)
                inferred_from = f"{y_s}-01-01"
                inferred_to = f"{y_s}-12-31"

        # Strip conversational scaffolding
        stripped = _CONVERSATIONAL_PREFIX_RE.sub(" ", q_no_quotes)
        stripped = _RECENCY_RE.sub(" ", stripped)

        raw_tokens = re.findall(r"[A-Za-zÀ-ÿ0-9'’-]{2,}", stripped)
        terms: list[str] = []
        seen_fold: set[str] = set()
        for rt in raw_tokens:
            for part in re.split(r"['’\-]", rt):
                tok = _clean_fts_token(part)
                if len(tok) < 2:
                    continue
                tf = fold_ascii(tok)
                if tf in _FR_STOPWORDS or tf in _FR_MONTHS or re.fullmatch(r"202[0-9]", tf):
                    continue
                if len(tf) < 3 and not tok.isupper():
                    continue
                if tf not in seen_fold:
                    seen_fold.add(tf)
                    terms.append(tok)

        # Fallback: if stripping removed everything, keep non-punctuation tokens
        if not terms and not quotes and q.strip():
            for rt in re.findall(r"[A-Za-zÀ-ÿ0-9]{2,}", q):
                tok = _clean_fts_token(rt)
                tf = fold_ascii(tok)
                if len(tok) >= 2 and tf not in seen_fold:
                    seen_fold.add(tf)
                    terms.append(tok)

        # Build synonym-expanded FTS groups & highlight terms
        expanded_groups: list[list[str]] = []
        synonym_used: list[str] = []
        highlight_terms: list[str] = list(quotes)
        for t in terms:
            tf = fold_ascii(t)
            highlight_terms.append(t)
            syns = _CIVIC_SYNONYMS.get(tf)
            if syns:
                expanded_groups.append(syns)
                synonym_used.extend([s.rstrip("*") for s in syns[:4]])
                highlight_terms.extend([s.rstrip("*") for s in syns if len(s) >= 3])
            elif tf in self._alias_map:
                alts = []
                for a in self._alias_map[tf][:4]:
                    cleaned = " ".join(_clean_fts_token(p) for p in a.split() if _clean_fts_token(p))
                    if cleaned:
                        alts.append(cleaned)
                expanded_groups.append(alts or [t])
            else:
                expanded_groups.append([t])

        # Build FTS5 match expression
        fts_parts: list[str] = []
        for grp in expanded_groups:
            if len(grp) == 1:
                g = grp[0]
                if " " in g:
                    fts_parts.append(f'"{g}"')
                elif g.endswith("*"):
                    fts_parts.append(g)
                else:
                    fts_parts.append(f'"{g}"')
            else:
                or_items = []
                for g in grp:
                    if g.endswith("*"):
                        base = _clean_fts_token(g[:-1])
                        if len(base) >= 3:
                            or_items.append(f"{base}*")
                    elif " " in g:
                        or_items.append(f'"{g}"')
                    else:
                        clean = _clean_fts_token(g)
                        if clean:
                            or_items.append(f'"{clean}"')
                if or_items:
                    fts_parts.append("(" + " OR ".join(dict.fromkeys(or_items)) + ")")

        for qu in quotes:
            safe_q = qu.replace('"', " ").strip()
            if safe_q:
                fts_parts.append(f'"{safe_q}"')

        fts_strict = " AND ".join(fts_parts)
        fts_broad = " OR ".join(fts_parts) if len(fts_parts) > 1 else ""

        # Deduplicate highlight terms (longest first so regex highlights phrases cleanly)
        hl_dedup: list[str] = []
        seen_hl: set[str] = set()
        for h in highlight_terms:
            hf = fold_ascii(h).strip()
            if len(hf) >= 3 and hf not in seen_hl:
                seen_hl.add(hf)
                hl_dedup.append(h.strip())
        hl_dedup.sort(key=len, reverse=True)

        return {
            "raw": q,
            "terms": terms,
            "quotes": quotes,
            "wants_recency": wants_recency,
            "is_synthesis_like": is_synthesis_like,
            "inferred_from": inferred_from,
            "inferred_to": inferred_to,
            "fts_strict": fts_strict,
            "fts_broad": fts_broad,
            "synonyms_applied": list(dict.fromkeys(synonym_used))[:6],
            "highlight_terms": hl_dedup[:18],
        }

    def _entity_ledger_rowids(
        self,
        con: sqlite3.Connection,
        terms: list[str],
        *,
        limit: int = 200,
    ) -> list[int]:
        pks: list[str] = []
        for t in terms:
            if len(t) >= 4:
                pk = phonetic_key_mali(t)
                if len(pk) >= 4:
                    pks.append(pk)
        # Also include multi-word entity key when 2+ consecutive terms look like a name
        if len(terms) >= 2:
            full_pk = phonetic_key_mali(" ".join(terms[:3]))
            if len(full_pk) >= 6:
                pks.insert(0, full_pk)
        pks = list(dict.fromkeys(pks))[:4]
        if not pks:
            return []
        ph = ",".join("?" for _ in pks)
        rows = con.execute(
            f"""
            SELECT story_rowid, COUNT(DISTINCT phonetic_key) AS n_hit, MAX(date_int) AS max_d
            FROM ortm_entity_ledger
            WHERE phonetic_key IN ({ph})
            GROUP BY story_rowid
            ORDER BY n_hit DESC, max_d DESC
            LIMIT ?
            """,
            (*pks, limit),
        ).fetchall()
        return [int(r["story_rowid"]) for r in rows]

    def _find_best_utterance_match(
        self,
        transcript: str,
        summary: str,
        highlight_terms: list[str],
        fallback_start: int = 0,
    ) -> tuple[int, int, str]:
        """Return (match_sec, match_end_sec, best_snippet)."""
        fb = max(0, int(fallback_start or 0))
        if not transcript:
            return fb, fb, (summary or "")[:260]

        utterances = _parse_utterances(transcript, fb)
        if not utterances:
            return fb, fb, (summary or "")[:260]

        if not highlight_terms:
            if summary and len(summary.strip()) >= 20:
                s_clean = summary.strip()
                return fb, fb, (s_clean[:257].rstrip() + "…" if len(s_clean) > 260 else s_clean)
            u0 = utterances[0]
            return u0["start_sec"], u0["end_sec"], u0["text"][:260]

        folded_terms = [fold_ascii(t) for t in highlight_terms if len(t) >= 3]
        best_idx = 0
        best_score = -1.0
        for i, u in enumerate(utterances):
            tf = fold_ascii(u["text"])
            score = 0.0
            for ft in folded_terms:
                if " " in ft:
                    if ft in tf:
                        score += 6.0
                elif ft in tf:
                    score += 2.0 + (0.6 if re.search(rf"\b{re.escape(ft)}", tf) else 0.0)
            if score > best_score:
                best_score = score
                best_idx = i

        if best_score <= 0:
            # Check summary first, fall back to opening utterance
            if summary:
                return fb, fb, summary[:260]
            u0 = utterances[0]
            return u0["start_sec"], u0["end_sec"], u0["text"][:260]

        u = utterances[best_idx]
        # Stitch one neighbor utterance if current line is short for readability
        snippet_parts = [u["text"]]
        if len(u["text"]) < 140 and best_idx + 1 < len(utterances):
            snippet_parts.append(utterances[best_idx + 1]["text"])
        snippet = " ".join(snippet_parts).strip()
        if len(snippet) > 300:
            snippet = snippet[:297].rstrip() + "…"
        return u["start_sec"], u["end_sec"], snippet

    def _row_to_result(
        self,
        row: sqlite3.Row,
        parsed: dict[str, Any],
        *,
        score: float = 0.0,
        source: str = "fts",
    ) -> dict[str, Any]:
        start_sec = int(row["start_sec"] or 0)
        end_sec = int(row["end_sec"] or start_sec)
        match_sec, match_end_sec, snippet = self._find_best_utterance_match(
            row["transcript"] or "",
            row["summary"] or "",
            parsed["highlight_terms"],
            start_sec,
        )
        video_id = row["video_id"] or ""
        series_id = row["series"] or "jt_20h"
        return {
            "id": row["id"],
            "video_id": video_id,
            "title": row["title"] or "Reportage ORTM",
            "summary": row["summary"] or "",
            "date": row["date"] or "",
            "year": int(row["year"] or 0),
            "series": series_id,
            "series_label": SERIES_LABELS.get(series_id, series_id.replace("_", " ").title()),
            "presenter": row["presenter"] or "",
            "start_sec": start_sec,
            "end_sec": end_sec,
            "match_sec": match_sec,
            "match_end_sec": match_end_sec,
            "match_timecode": _format_ts(match_sec),
            "snippet": snippet,
            "youtube_url": row["youtube_url"] or f"https://www.youtube.com/watch?v={video_id}",
            "watch_url": f"https://www.youtube.com/watch?v={video_id}&t={match_sec}s" if video_id else "",
            "thumbnail_url": f"https://i.ytimg.com/vi/{video_id}/hqdefault.jpg" if video_id else "",
            "people": _safe_json_list(row["people_json"])[:6],
            "places": _safe_json_list(row["places_json"])[:6],
            "topics": _safe_json_list(row["topics_json"])[:4],
            "score": round(score, 4),
            "match_source": source,
        }

    def search(
        self,
        q: str = "",
        *,
        series: str = "",
        date_from: str = "",
        date_to: str = "",
        sort: str = "auto",
        limit: int = 20,
        offset: int = 0,
    ) -> dict[str, Any]:
        t0 = time.perf_counter()
        limit = max(1, min(60, int(limit)))
        offset = max(0, int(offset))
        sort = sort if sort in {"auto", "relevance", "recent"} else "auto"

        if not self.is_ready():
            return {"results": [], "total": 0, "ready": False, "elapsed_ms": 0}

        con = self._conn()
        parsed = self.parse_query(q)
        effective_from = date_from.strip() or parsed["inferred_from"]
        effective_to = date_to.strip() or parsed["inferred_to"]
        series_clean = series.strip()

        where_clauses: list[str] = []
        where_params: list[Any] = []
        if series_clean:
            where_clauses.append("s.series = ?")
            where_params.append(series_clean)
        if effective_from:
            where_clauses.append("s.date >= ? AND s.date GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]'")
            where_params.append(effective_from)
        if effective_to:
            where_clauses.append("s.date <= ? AND s.date GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]'")
            where_params.append(effective_to)
        filter_sql = (" AND " + " AND ".join(where_clauses)) if where_clauses else ""

        # Empty query → return latest real news broadcasts feed (skip generic jingles/credits)
        if not parsed["fts_strict"]:
            browse_skip = (
                " AND LOWER(COALESCE(s.title,'')) NOT LIKE '%générique%'"
                " AND LOWER(COALESCE(s.title,'')) NOT LIKE '%generique%'"
                " AND LOWER(COALESCE(s.title,'')) NOT LIKE '%fin du journal%'"
                " AND LENGTH(TRIM(COALESCE(s.summary, s.transcript, ''))) >= 30"
            )
            total = int(
                con.execute(
                    f"SELECT COUNT(*) FROM ortm_stories s WHERE 1=1 {filter_sql}",
                    where_params,
                ).fetchone()[0]
            )
            order_sql = (
                "ORDER BY CASE WHEN s.date GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]' THEN s.date ELSE '0000-00-00' END DESC, s.start_sec ASC"
            )
            rows = con.execute(
                f"SELECT s.* FROM ortm_stories s WHERE 1=1 {filter_sql} {browse_skip} {order_sql} LIMIT ? OFFSET ?",
                (*where_params, limit, offset),
            ).fetchall()
            results = [self._row_to_result(r, parsed, score=0.0, source="browse") for r in rows]
            return {
                "query": q,
                "results": results,
                "total": total,
                "limit": limit,
                "offset": offset,
                "effective_sort": "recent",
                "auto_recency": False,
                "highlight_terms": [],
                "synonyms_applied": [],
                "is_synthesis_like": False,
                "semantic_used": False,
                "inferred_from": effective_from,
                "inferred_to": effective_to,
                "elapsed_ms": round((time.perf_counter() - t0) * 1000, 1),
            }

        auto_recency = sort == "auto" and parsed["wants_recency"]
        effective_sort = "recent" if (sort == "recent" or auto_recency) else "relevance"

        # 1. FTS5 candidates (strict AND first; broaden to OR if too few results)
        # bm25 column order: id, title, summary, transcript, topics_json, places_json, people_json, chyrons_json
        bm25_weights = "bm25(ortm_fts, 0.0, 8.0, 4.0, 1.5, 2.0, 3.0, 4.5, 3.5)"
        pool_limit = max(180, offset + limit + 60)

        def run_fts(expr: str) -> list[sqlite3.Row]:
            if not expr:
                return []
            order = (
                "CASE WHEN s.date GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]' THEN s.date ELSE '0000-00-00' END DESC, rank ASC"
                if effective_sort == "recent"
                else "rank ASC, CASE WHEN s.date GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]' THEN s.date ELSE '0000-00-00' END DESC"
            )
            try:
                return con.execute(
                    f"""
                    SELECT s.*, {bm25_weights} AS rank
                    FROM ortm_fts
                    JOIN ortm_stories s ON s.rowid = ortm_fts.rowid
                    WHERE ortm_fts MATCH ? {filter_sql}
                    ORDER BY {order}
                    LIMIT ?
                    """,
                    (expr, *where_params, pool_limit),
                ).fetchall()
            except sqlite3.OperationalError as exc:
                logger.warning("FTS query error for %r: %s", expr, exc)
                return []

        fts_rows = run_fts(parsed["fts_strict"])
        broadened = False
        if len(fts_rows) < 5 and parsed["fts_broad"]:
            broad_rows = run_fts(parsed["fts_broad"])
            if len(broad_rows) > len(fts_rows):
                seen_ids = {r["id"] for r in fts_rows}
                for br in broad_rows:
                    if br["id"] not in seen_ids:
                        fts_rows.append(br)
                        seen_ids.add(br["id"])
                broadened = True

        # 2. Phonetic entity ledger boost/recall
        ledger_rids = self._entity_ledger_rowids(con, parsed["terms"], limit=100)
        ledger_rows_map: dict[str, sqlite3.Row] = {}
        if ledger_rids:
            ph = ",".join("?" for _ in ledger_rids)
            for r in con.execute(
                f"SELECT s.* FROM ortm_stories s WHERE s.rowid IN ({ph}) {filter_sql}",
                (*ledger_rids, *where_params),
            ).fetchall():
                ledger_rows_map[r["id"]] = r

        # 3. Optional hybrid semantic vector boost (only when GEMINI_API_KEY is configured)
        semantic_used = False
        vec_hits: list[tuple[str, float]] = []
        if self.semantic_enabled and len(parsed["terms"]) >= 1:
            vec_hits = self._vector_candidates(q, top_k=80)
            if vec_hits:
                semantic_used = True

        # 4. Reciprocal Rank Fusion
        rrf_scores: dict[str, float] = {}
        row_map: dict[str, sqlite3.Row] = {}
        src_map: dict[str, str] = {}

        for rank_i, r in enumerate(fts_rows):
            sid = r["id"]
            row_map[sid] = r
            src_map[sid] = "fts"
            rrf_scores[sid] = rrf_scores.get(sid, 0.0) + 1.0 / (40.0 + rank_i)

        for rank_i, (sid, r) in enumerate(ledger_rows_map.items()):
            row_map.setdefault(sid, r)
            src_map[sid] = "fts+entity" if sid in src_map else "entity"
            rrf_scores[sid] = rrf_scores.get(sid, 0.0) + 0.55 / (50.0 + rank_i)

        if vec_hits:
            missing_ids = [sid for sid, _ in vec_hits if sid not in row_map]
            if missing_ids:
                ph = ",".join("?" for _ in missing_ids)
                for r in con.execute(
                    f"SELECT s.* FROM ortm_stories s WHERE s.id IN ({ph}) {filter_sql}",
                    (*missing_ids, *where_params),
                ).fetchall():
                    row_map[r["id"]] = r
            for rank_i, (sid, _cos) in enumerate(vec_hits):
                if sid not in row_map:
                    continue
                src_map[sid] = "hybrid" if sid in src_map else "semantic"
                rrf_scores[sid] = rrf_scores.get(sid, 0.0) + 0.85 / (45.0 + rank_i)

        def _date_sort_key(sid: str) -> str:
            d = row_map[sid]["date"] or ""
            return d if re.fullmatch(r"\d{4}-\d{2}-\d{2}", d) else "0000-00-00"

        if effective_sort == "recent":
            ordered_ids = sorted(
                rrf_scores.keys(),
                key=lambda sid: (_date_sort_key(sid), rrf_scores[sid]),
                reverse=True,
            )
        else:
            ordered_ids = sorted(
                rrf_scores.keys(),
                key=lambda sid: (rrf_scores[sid], _date_sort_key(sid)),
                reverse=True,
            )

        # Estimate true total from FTS count when not capped
        total = len(ordered_ids)
        if not broadened and parsed["fts_strict"] and len(fts_rows) >= pool_limit:
            try:
                exact_cnt = int(
                    con.execute(
                        f"SELECT COUNT(*) FROM ortm_fts JOIN ortm_stories s ON s.rowid = ortm_fts.rowid WHERE ortm_fts MATCH ? {filter_sql}",
                        (parsed["fts_strict"], *where_params),
                    ).fetchone()[0]
                )
                total = max(total, exact_cnt)
            except Exception:
                pass

        page_ids = ordered_ids[offset : offset + limit]
        results = [
            self._row_to_result(row_map[sid], parsed, score=rrf_scores[sid], source=src_map.get(sid, "fts"))
            for sid in page_ids
        ]

        return {
            "query": q,
            "results": results,
            "total": total,
            "limit": limit,
            "offset": offset,
            "effective_sort": effective_sort,
            "auto_recency": auto_recency,
            "broadened": broadened,
            "highlight_terms": parsed["highlight_terms"],
            "synonyms_applied": parsed["synonyms_applied"],
            "is_synthesis_like": parsed["is_synthesis_like"],
            "semantic_used": semantic_used,
            "inferred_from": effective_from,
            "inferred_to": effective_to,
            "elapsed_ms": round((time.perf_counter() - t0) * 1000, 1),
        }

    def get_story(self, story_id: str, q: str = "") -> dict[str, Any] | None:
        if not self.is_ready():
            return None
        con = self._conn()
        row = con.execute("SELECT * FROM ortm_stories WHERE id = ?", (story_id,)).fetchone()
        if row is None:
            return None
        parsed = self.parse_query(q) if q.strip() else {"highlight_terms": []}
        hl_terms = parsed["highlight_terms"]
        folded_hl = [fold_ascii(t) for t in hl_terms if len(t) >= 3]

        start_sec = int(row["start_sec"] or 0)
        end_sec = int(row["end_sec"] or start_sec)
        utterances = _parse_utterances(row["transcript"] or "", start_sec)
        best_match_sec = start_sec
        best_score = 0
        for u in utterances:
            tf = fold_ascii(u["text"])
            hits = sum(1 for ft in folded_hl if ft in tf)
            u["matched"] = hits > 0
            if hits > best_score:
                best_score = hits
                best_match_sec = u["start_sec"]

        # Related stories from same broadcast
        siblings = [
            {
                "id": r["id"],
                "title": r["title"] or "Reportage ORTM",
                "start_sec": int(r["start_sec"] or 0),
                "timecode": _format_ts(int(r["start_sec"] or 0)),
            }
            for r in con.execute(
                "SELECT id, title, start_sec FROM ortm_stories WHERE video_id = ? AND id != ? ORDER BY start_sec ASC LIMIT 12",
                (row["video_id"], story_id),
            ).fetchall()
        ]

        video_id = row["video_id"] or ""
        series_id = row["series"] or "jt_20h"
        return {
            "id": row["id"],
            "video_id": video_id,
            "title": row["title"] or "Reportage ORTM",
            "summary": row["summary"] or "",
            "date": row["date"] or "",
            "year": int(row["year"] or 0),
            "series": series_id,
            "series_label": SERIES_LABELS.get(series_id, series_id.replace("_", " ").title()),
            "presenter": row["presenter"] or "",
            "start_sec": start_sec,
            "end_sec": end_sec,
            "match_sec": best_match_sec,
            "youtube_url": row["youtube_url"] or f"https://www.youtube.com/watch?v={video_id}",
            "watch_url": f"https://www.youtube.com/watch?v={video_id}&t={best_match_sec}s" if video_id else "",
            "thumbnail_url": f"https://i.ytimg.com/vi/{video_id}/hqdefault.jpg" if video_id else "",
            "topics": _safe_json_list(row["topics_json"]),
            "places": _safe_json_list(row["places_json"]),
            "people": _safe_json_list(row["people_json"]),
            "chyrons": _clean_chyrons(row["chyrons_json"]),
            "utterances": utterances,
            "siblings": siblings,
            "highlight_terms": hl_terms,
        }

    def synthesize_answer(self, q: str, limit: int = 8) -> dict[str, Any]:
        """Optional BYO-key grounded synthesis (local self-hosted mode only)."""
        if not self.ai_enabled:
            raise PermissionError("ai_disabled")
        search_res = self.search(q, sort="auto", limit=limit)
        items = search_res.get("results") or []
        if not items:
            return {"answer": "Aucun extrait ORTM pertinent trouvé pour cette question.", "citations": []}

        context_lines = []
        citations = []
        for idx, it in enumerate(items, start=1):
            citations.append({
                "n": idx,
                "id": it["id"],
                "title": it["title"],
                "date": it["date"],
                "series_label": it["series_label"],
                "match_sec": it["match_sec"],
                "timecode": it["match_timecode"],
                "watch_url": it["watch_url"],
            })
            context_lines.append(
                f"[{idx}] {it['date']} — {it['series_label']} — {it['title']} ({it['match_timecode']})\n"
                f"Résumé: {it['summary']}\nExtrait: {it['snippet']}"
            )

        from google import genai

        if self._genai_client is None:
            self._genai_client = genai.Client(api_key=os.environ["GEMINI_API_KEY"])

        prompt = (
            "Tu es un assistant d'archive factuel pour les journaux télévisés de l'ORTM (Mali). "
            "Réponds de façon concise en français (ou dans la langue de la question) en te basant UNIQUEMENT "
            "sur les extraits numérotés ci-dessous. Cite chaque affirmation avec [1], [2], etc. "
            "Si les extraits ne permettent pas de répondre avec certitude, dis-le clairement.\n\n"
            f"Question: {q}\n\n"
            "Extraits ORTM:\n" + "\n\n".join(context_lines)
        )
        resp = self._genai_client.models.generate_content(
            model=SYNTHESIS_MODEL,
            contents=prompt,
        )
        return {
            "answer": (resp.text or "").strip(),
            "citations": citations,
            "model": SYNTHESIS_MODEL,
        }

    def retrieve_for_chat(
        self,
        messages: list[dict[str, Any]],
        *,
        series: str = "",
        limit: int = 8,
    ) -> dict[str, Any]:
        """Retrieve diverse, transcript-enriched ORTM clips for a multi-turn chat turn."""
        user_turns = [
            str(m.get("content") or "").strip()
            for m in messages
            if str(m.get("role") or "") == "user" and str(m.get("content") or "").strip()
        ]
        if not user_turns:
            return {"query": "", "citations": [], "context_text": "", "search_meta": {}}

        latest_q = user_turns[-1]
        effective_q = latest_q

        # Follow-up query enrichment when latest turn is short/anaphoric
        if len(user_turns) > 1:
            is_followup = len(latest_q) < 85 or bool(
                re.search(
                    r"(?i)\b(il|elle|ils|elles|lui|leur|ça|cela|celui|celle|ceux|celles|"
                    r"en\s+202\d|et\s+|aussi|autre|autres|plus\s+de\s+d[ée]tails?|pr[ée]cis|"
                    r"lesquels?|lesquelles?|quand\s+exactement|son|sa|ses|ce\s+projet|cette)\b",
                    latest_q,
                )
            )
            if is_followup:
                prev_parsed = self.parse_query(user_turns[-2])
                prev_terms = [t for t in prev_parsed.get("terms", []) if len(t) >= 3][:3]
                cur_fold = fold_ascii(latest_q)
                add_terms = [t for t in prev_terms if fold_ascii(t) not in cur_fold]
                if add_terms:
                    effective_q = f"{latest_q} {' '.join(add_terms)}"

        limit = max(3, min(12, int(limit)))
        search_res = self.search(
            effective_q,
            series=series,
            sort="auto",
            limit=max(limit * 3, 24),
        )
        raw_items = search_res.get("results") or []

        # Deduplicate to max 2 stories per broadcast video_id for rich cross-date coverage
        selected: list[dict[str, Any]] = []
        vid_counts: dict[str, int] = {}
        for it in raw_items:
            vid = str(it.get("video_id") or "")
            if vid_counts.get(vid, 0) >= 2:
                continue
            vid_counts[vid] = vid_counts.get(vid, 0) + 1
            selected.append(it)
            if len(selected) >= limit:
                break

        con = self._conn()
        citations: list[dict[str, Any]] = []
        context_lines: list[str] = []
        parsed_hl = self.parse_query(effective_q)
        hl_folds = [fold_ascii(t) for t in parsed_hl.get("highlight_terms", []) if len(t) >= 3]

        for idx, it in enumerate(selected, start=1):
            citations.append({
                "n": idx,
                "id": it["id"],
                "video_id": it["video_id"],
                "title": it["title"],
                "date": it["date"],
                "series": it["series"],
                "series_label": it["series_label"],
                "match_sec": it["match_sec"],
                "timecode": it["match_timecode"],
                "thumbnail_url": it["thumbnail_url"],
                "watch_url": it["watch_url"],
                "snippet": it["snippet"],
            })

            # Enrich with up to ~650 chars of relevant timestamped transcript lines
            tx_excerpt = it.get("snippet") or ""
            try:
                row = con.execute(
                    "SELECT transcript FROM ortm_stories WHERE id = ?", (it["id"],)
                ).fetchone()
                if row and row["transcript"]:
                    utts = _parse_utterances(row["transcript"], it.get("start_sec", 0))
                    if utts:
                        # Score utterances by match terms; keep best window around top hit
                        best_i = 0
                        best_sc = -1
                        for ui, u in enumerate(utts):
                            uf = fold_ascii(u["text"])
                            sc = sum(1 for hf in hl_folds if hf in uf)
                            if sc > best_sc:
                                best_sc = sc
                                best_i = ui
                        win_start = max(0, best_i - 1)
                        picked: list[str] = []
                        tot_len = 0
                        for u in utts[win_start : win_start + 8]:
                            line = f"[{u['timecode']}] {u['text']}"
                            if tot_len + len(line) > 650 and picked:
                                break
                            picked.append(line)
                            tot_len += len(line) + 1
                        if picked:
                            tx_excerpt = "\n".join(picked)
            except Exception:
                pass

            people_str = ", ".join(it.get("people") or [])
            meta_extra = f" | Personnes: {people_str}" if people_str else ""
            context_lines.append(
                f"[{idx}] {it['date'] or 'date inconnue'} — {it['series_label']} — {it['title']} (à {it['match_timecode']}){meta_extra}\n"
                f"Résumé: {it['summary']}\n"
                f"Extrait transcription:\n{tx_excerpt}"
            )

        return {
            "query": effective_q,
            "citations": citations,
            "context_text": "\n\n".join(context_lines),
            "search_meta": {
                "total": search_res.get("total", 0),
                "semantic_used": bool(search_res.get("semantic_used")),
                "auto_recency": bool(search_res.get("auto_recency")),
                "elapsed_ms": search_res.get("elapsed_ms", 0),
            },
        }

    def stream_chat(
        self,
        messages: list[dict[str, Any]],
        *,
        series: str = "",
        limit: int = 8,
    ):
        """Yield structured events: sources -> delta* -> done."""
        t0 = time.perf_counter()
        ret = self.retrieve_for_chat(messages, series=series, limit=limit)
        citations = ret["citations"]
        meta = ret["search_meta"]

        yield {
            "type": "sources",
            "citations": citations,
            "query": ret["query"],
            "total": meta.get("total", 0),
            "semantic_used": meta.get("semantic_used", False),
            "elapsed_ms": meta.get("elapsed_ms", 0),
        }

        if not citations:
            yield {
                "type": "delta",
                "text": "Je n'ai trouvé aucun reportage ORTM correspondant à votre question dans l'archive. Essayez de reformuler avec d'autres mots-clés ou un nom de personne / lieu.",
            }
            yield {"type": "done", "model": "none", "elapsed_ms": round((time.perf_counter() - t0) * 1000, 1)}
            return

        if not self.ai_enabled:
            lines = [
                "Mode hors-ligne sans clé `GEMINI_API_KEY` : voici les extraits vidéo ORTM les plus pertinents retrouvés directement dans la base locale :\n"
            ]
            for c in citations[:5]:
                lines.append(f"- **{c['title']}** ({c['series_label']}, {c['date'] or 'date inconnue'} à {c['timecode']}) [{c['n']}] — {c['snippet'][:180]}")
            lines.append("\n*Ajoutez `GEMINI_API_KEY` dans `.env` pour activer les réponses rédigées par l'IA.*")
            yield {"type": "delta", "text": "\n".join(lines)}
            yield {"type": "done", "mode": "search_fallback", "elapsed_ms": round((time.perf_counter() - t0) * 1000, 1)}
            return

        from google import genai
        from google.genai import types as gtypes

        if self._genai_client is None:
            self._genai_client = genai.Client(api_key=os.environ["GEMINI_API_KEY"])

        system_instruction = (
            "Tu es l'assistant conversationnel officiel d'archive de l'ORTM (Office de Radiodiffusion Télévision du Mali). "
            "Réponds de façon claire, structurée et factuelle en français (ou dans la langue de la question). "
            "Base UNIQUEMENT tes affirmations sur les extraits vidéo numérotés fournis pour ce tour. "
            "Cite systématiquement tes sources en ligne avec [1], [2], etc. (juste après les faits concernés) et "
            "précise les dates et émissions lorsque c'est pertinent (ex. « au JT 20h du 8 décembre 2026 »). "
            "Utilise du Markdown propre (paragraphes courts, listes à puces concises, gras sur les points clés). "
            "N'invente aucun chiffre ni déclaration absents des extraits ; si les extraits ne couvrent pas "
            "complètement la question, dis-le honnêtement."
        )

        # Pass last 6 turns of conversation history, injecting retrieved ORTM excerpts into latest user turn
        trimmed = [
            {"role": str(m.get("role") or "user"), "content": str(m.get("content") or "").strip()}
            for m in messages[-6:]
            if str(m.get("content") or "").strip()
        ]
        contents: list[Any] = []
        for i, m in enumerate(trimmed):
            role = "model" if m["role"] == "assistant" else "user"
            text = m["content"]
            if i == len(trimmed) - 1 and role == "user":
                text = (
                    f"Question de l'utilisateur : {text}\n\n"
                    f"Extraits d'archives ORTM retrouvés pour répondre :\n{ret['context_text']}"
                )
            contents.append(
                gtypes.Content(role=role, parts=[gtypes.Part(text=text)])
            )

        try:
            stream = self._genai_client.models.generate_content_stream(
                model=SYNTHESIS_MODEL,
                contents=contents,
                config=gtypes.GenerateContentConfig(
                    system_instruction=system_instruction,
                    temperature=0.25,
                ),
            )
            for chunk in stream:
                piece = getattr(chunk, "text", None) or ""
                if piece:
                    yield {"type": "delta", "text": piece}
        except Exception as exc:
            logger.exception("stream_chat Gemini error")
            yield {"type": "error", "message": str(exc)}

        yield {
            "type": "done",
            "model": SYNTHESIS_MODEL,
            "elapsed_ms": round((time.perf_counter() - t0) * 1000, 1),
        }

