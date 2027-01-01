# Kibaru

**Kibaru** (*« nouvelle / information »* en bambara) est un moteur conversationnel et une archive vidéo horodatée open source pour les journaux télévisés et émissions de l'**ORTM** (Office de Radiodiffusion Télévision du Mali) : JT 20h, JT 13h, JT 19h30, Conseil des Ministres, FAMa, Défense Citoyenne, AES Actu, Mali Kura et plus encore.

- **En ligne :** [kibaru-ml.vercel.app](https://kibaru-ml.vercel.app)
- **Zéro clé API requise en local** : recherche plein texte FTS5 + index phonétique malien de 454 000+ entités.
- **Mise à jour quotidienne** : l'archive `ortm_archive.sqlite.gz` (avec embeddings `int8` 768 dims) est regénérée automatiquement chaque nuit après la diffusion du JT.

---

## Démarrage rapide (Local — moins de 2 minutes)

### Option A : Docker Compose (recommandé)
```bash
git clone https://github.com/nabrgm/kibaru.git
cd kibaru
docker compose up --build
```
Ouvrez **http://localhost:8000**. Au premier lancement, la base `ortm_archive.sqlite.gz` est téléchargée et vérifiée (SHA-256) automatiquement.

### Option B : Python
```bash
git clone https://github.com/nabrgm/kibaru.git
cd kibaru
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt

# Télécharger la dernière archive ORTM (ou mettre à jour)
python scripts/update_db.py

# Lancer l'application
uvicorn backend.app:app --host 0.0.0.0 --port 8000
```
Ouvrez **http://localhost:8000**.

---

## Fonctionnalités

- **Interface Chat LLM-first + onglet Explorer** : posez une question en langage naturel avec suivi multi-tour, citations cliquables `[1]`, `[2]` et lecteur vidéo YouTube synchronisé à la seconde exacte.
- **Recherche instantanée (<25 ms, hors ligne)** : SQLite FTS5 pondéré (`titre`, `résumé`, `bandeaux`, `personnes`, `lieux`, `transcription`).
- **Tolérance phonétique malienne** : `ortm_entity_ledger` regroupe les variantes de transcription (`Goita` / `Goïta`, `Koulibaly` / `Coulibaly`, `Jeneba` / `Djénéba`, `Douenza` / `Douentza`, etc.).
- **Citations exactes & détection automatique de récence** : `"Conseil des ministres"`, `dernière fois EDM délestage`, expansion lexicale civique hors ligne.

## Optionnel : Réponses IA & Recherche sémantique (`GEMINI_API_KEY`)

L'archive inclut les vecteurs quantifiés `int8` (`ortm_embeddings_int8`, 768 dims). En local :

```bash
cp .env.example .env
# Ajoutez votre clé GEMINI_API_KEY dans .env
```

Sans clé API, Kibaru fonctionne en mode recherche hors ligne avec restitution directe des extraits vidéo pertinents.

---

## Serveur MCP (pour les agents IA)

`mcp_server/` permet à un agent IA (Claude, Hermes, Cursor, etc.) de chercher dans les archives et de citer chaque reportage avec sa date et son lien vidéo, sans clé API. Installation : [`mcp_server/README.md`](mcp_server/README.md).

---

## Mise à jour quotidienne des données

```bash
python scripts/update_db.py
```

Le script vérifie `manifest.json` (SHA-256), télécharge uniquement s'il y a une nouvelle édition, et remplace la base de manière atomique.

---

## Structure du dépôt

```text
kibaru/
├── backend/
│   ├── app.py              # API FastAPI (chat SSE, recherche, téléchargements)
│   ├── search_engine.py    # Moteur FTS5 + index phonétique + vecteurs optionnels
│   └── gazetteer.json      # Variantes orthographiques maliennes
├── frontend/
│   └── index.html          # Interface web Chat + Explorer (aucun build requis)
├── mcp_server/
│   ├── server.py           # Serveur MCP : recherche, lecture, nouveautés (pour agents IA)
│   ├── relevance.py        # Filtre des résultats hors sujet
│   └── client.py           # Lecture de l'API publique (stdlib Python)
├── scripts/
│   └── update_db.py        # Téléchargement / mise à jour SHA-256 (stdlib Python)
├── data/
│   └── manifest.json       # Métadonnées de la dernière archive quotidienne
├── Dockerfile
├── docker-compose.yml
├── PRODUCT.md
├── DESIGN.md
└── LICENSE
```

## Licence & Attribution

- **Code :** Licence **MIT** — voir [`LICENSE`](LICENSE).
- **Contenus vidéo :** Toutes les vidéos diffusées appartiennent à l'**ORTM** (*Office de Radiodiffusion Télévision du Mali*). Kibaru n'héberge aucun fichier vidéo : il indexe et intègre uniquement les vidéos officielles publiées sur YouTube.
- Pour toute demande de retrait ou contact : ouvrez une issue GitHub.
