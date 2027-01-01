# Serveur MCP de Kibaru

Ce serveur permet à un agent IA (Claude, Hermes, Cursor ou tout autre client [MCP](https://modelcontextprotocol.io)) de
chercher dans les archives de l'ORTM avec Kibaru, et de citer chaque reportage avec sa date et son lien vidéo.

| Outil | Ce qu'il fait |
| --- | --- |
| `search_reports(subject, date_from, date_to, limit)` | Les reportages sur un sujet, les plus pertinents d'abord |
| `read_report(report_id, from_second)` | La transcription complète d'un reportage, avec la seconde de chaque ligne |
| `whats_new(subject, since, limit)` | Les reportages sur un sujet depuis une date, les plus récents d'abord |

Il lit seulement l'API publique (`/api/search`, `/api/story`, `/api/stats`) et ne demande aucune clé. Il n'appelle jamais
`/api/ask` ni `/api/chat`, qui utilisent Gemini.

## Installation

Python 3.11 ou plus, depuis la racine du dépôt :

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -r mcp_server/requirements.txt
```

Puis, dans la configuration de votre client MCP, avec les chemins complets :

```json
{
  "mcpServers": {
    "kibaru": {
      "command": "/chemin/vers/kibaru/.venv/bin/python",
      "args": ["/chemin/vers/kibaru/mcp_server/server.py"]
    }
  }
}
```

Par défaut, le serveur interroge [kibaru-ml.vercel.app](https://kibaru-ml.vercel.app). Pour interroger votre copie locale,
ajoutez `"env": {"KIBARU_BASE_URL": "http://localhost:8000"}`.

## Comment les résultats sont filtrés

Une personne saute d'un coup d'œil les résultats hors sujet. Un agent, lui, lit tout ce qu'il reçoit. Le serveur ajoute
donc deux étapes à la recherche de Kibaru :

1. Quand le sujet contient un mot comme « prix », il cherche deux fois : avec tous les mots, puis sans celui-là.
   « prix engrais » trouve ainsi les reportages sur l'engrais qui ne disent jamais « prix ».
2. `relevance.py` classe chaque résultat : `about` (le reportage parle du sujet), `mention` (un passage en parle), ou écarté.
   Le nombre de résultats écartés et trois de leurs titres sont donnés dans `left_out`.

Trois recherches faites sur le site le 1er janvier 2027 :

| Sujet | Depuis | Trouvés par le site | Gardés |
| --- | --- | --- | --- |
| prix engrais | janvier 2026 | 12 avec les deux mots, 92 avec « engrais » | 23 |
| énergie solaire | octobre 2026 | 42 avec les deux mots, 64 avec « solaire » | 41 |
| prix transport commerçants | octobre 2026 | 2 avec les trois mots, 4 sans « prix » | 3 |

`search_reports` lit les 60 premiers résultats de chaque recherche, et `whats_new` jusqu'à 180.

## Limites

- Le filtre voit le titre, le résumé, les thèmes et un extrait, pas toute la transcription. Il peut manquer une information
  donnée au milieu d'un reportage sur un autre sujet.
- Les listes de mots `ANGLES` et `SAME_SUBJECT` de `relevance.py` ont été écrites à la main à partir de 8 recherches.
- Les passages en bambara non transcrits sont marqués `NOT TRANSCRIBED`, pour que l'agent ne devine pas ce qui a été dit.
- Chaque réponse rappelle que l'ORTM est une télévision d'État et que le texte est une transcription automatique.
- Pour ménager le site : une requête par seconde au plus, réponses gardées 10 minutes, un seul nouvel essai après une panne,
  et arrêt si le site répond 429.

## Tests

```bash
pip install pytest
pytest mcp_server/tests
```

Ils utilisent des réponses enregistrées du site et ne l'appellent jamais.
