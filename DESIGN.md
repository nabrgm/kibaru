# Kibaru — Design System (LLM-First Video Chat)

## Surface Mode & Spatial Thesis
- **Mode:** `Operate` (instant video search) + `Read` (timestamped transcript viewer).
- **Spatial Thesis:** One floating search omnibox, one single horizontal emission strip, and rich 16:9 broadcast video + snippet cards leading the first viewport immediately. All secondary controls (sort order, custom date range) live behind a single progressive-disclosure `Filtres` popover — zero exposed `<select>` menus, zero blank date boxes, zero multi-row chip walls.

## Palette (Luminous Daylight Default + Sleek Obsidian Dark)
### Light (default — always starts crisp & luminous unless user saved dark)
- `--canvas`: `#FAFAFA`
- `--surface`: `#FFFFFF`
- `--surface-subtle`: `#F3F3F1`
- `--ink`: `#111110`
- `--ink-secondary`: `#575653` (≥ 7:1 on white)
- `--ink-muted`: `#71706B` (≥ 4.6:1 on white)
- `--border`: `rgba(17, 17, 16, 0.08)`
- `--border-strong`: `rgba(17, 17, 16, 0.16)`
- `--accent`: `#1F6E66` (Saama deep teal — primary actions, active pills, active timestamp)
- `--accent-soft`: `#E6F3F1`
- `--highlight`: `#FEF08A` / `--highlight-ink`: `#713F12` (clean editorial marker highlight)

### Dark (`[data-theme="dark"]` — pure neutral obsidian, no muddy brown outlines)
- `--canvas`: `#0A0A0B`
- `--surface`: `#131315`
- `--surface-subtle`: `#1C1C1F`
- `--ink`: `#F5F5F4`
- `--ink-secondary`: `#A8A8A3`
- `--ink-muted`: `#858580`
- `--border`: `rgba(255, 255, 255, 0.08)`
- `--border-strong`: `rgba(255, 255, 255, 0.16)`
- `--accent`: `#2DD4BF`
- `--accent-soft`: `rgba(45, 212, 191, 0.14)`
- `--highlight`: `rgba(250, 204, 21, 0.22)` / `--highlight-ink`: `#FEF08A`

## Typography & Components
- **UI & Headlines:** `Inter`, -apple-system, BlinkMacSystemFont, sans-serif (`text-wrap: balance` on titles, `text-wrap: pretty` on snippets).
- **Timestamps Only:** `JetBrains Mono`, ui-monospace, monospace (`font-variant-numeric: tabular-nums`).
- **Omnibox Search:** Single rounded-pill bar (`height: 54px`, embedded circular submit arrow on the right, impossible to overflow at `320px+`).
- **Cards & Grid:** Spacious responsive video cards (2 columns on desktop when browsing; smooth transition to `440px feed | 1fr sticky Theatre Player` when watching a clip; full-bleed clean cards on mobile with smooth sheet player).
