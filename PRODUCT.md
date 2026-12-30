# Kibaru — Product Context

- **Product:** **Kibaru** (*"news / information"* in Bambara) — open-source LLM-first conversational video archive & search engine for ORTM (Office de Radiodiffusion Télévision du Mali) broadcasts (2020–present).
- **Audience:** Malian journalists, fact-checkers, researchers, civic-tech developers, diaspora, and citizens checking who said what and when on national TV.
- **Primary Task:** Ask a question in plain French (or English) → get a streaming, grounded answer with inline clickable video citations `[1]`, `[2]` → jump straight to the exact second in the official YouTube video with interactive transcript. Direct search & browsing live one tap away under **Explorer**.
- **Operating Principles:**
  - Zero API keys required locally by default (SQLite FTS5 + 454K-row Malian phonetic entity ledger).
  - Optional BYO `GEMINI_API_KEY` locally for hybrid semantic vector search & streaming AI synthesis.
  - Live deployment (`https://kibaru-ml.vercel.app`) includes hybrid semantic vector search + rate-limited streaming answers powered by Gemini.
  - Respectful attribution: official ORTM YouTube embeds only, never re-hosting broadcast video files.
