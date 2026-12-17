import os
import json
import time
import asyncio
from datetime import datetime
import feedparser
import edge_tts
from google import genai

# --- CONFIGURAZIONE ---
GEMINI_API_KEY = os.environ.get('GEMINI_API_KEY')
CARTELLA_WEB = './ed-9f8a2c4e1b7d3'
# Voci più naturali in italiano: 'it-IT-GiuseppeNeural' (maschile) o 'it-IT-IsabellaNeural' (femminile)
VOCE_PODCAST = 'it-IT-GiuseppeNeural'

FEED_RSS = {
    "Economia e Mercati": [
        "https://www.ilsole24ore.com/rss/economia.xml",
        "https://www.ilsole24ore.com/rss/finanza.xml",
    ],
    "Politica ed Esteri": [
        "https://www.ansa.it/sito/notizie/politica/politica_rss.xml",
        "https://www.ansa.it/sito/notizie/mondo/mondo_rss.xml",
    ],
    "Altre Notizie e Cronaca": [
        "https://www.ansa.it/sito/notizie/topnews/topnews_rss.xml",
        "https://www.ansa.it/sito/notizie/cronaca/cronaca_rss.xml",
    ],
}

os.makedirs(CARTELLA_WEB, exist_ok=True)


def estrai_immagine(entry):
    if 'media_content' in entry and entry.media_content:
        return entry.media_content[0].get('url', '')
    if 'enclosures' in entry and entry.enclosures:
        for enc in entry.enclosures:
            if enc.get('type', '').startswith('image'):
                return enc.get('href', '')
    if 'media_thumbnail' in entry and entry.media_thumbnail:
        return entry.media_thumbnail[0].get('url', '')
    return ''


def raccogli_notizie():
    print("1. Raccolgo le notizie e le immagini dai feed RSS...")
    articoli = []
    for categoria, urls in FEED_RSS.items():
        for url in urls:
            feed = feedparser.parse(url)
            for entry in feed.entries[:10]:  # Più articoli per maggiore profondità
                articoli.append({
                    "categoria": categoria,
                    "titolo": entry.get('title', '').strip(),
                    "sommario": entry.get('summary', '').strip()[:500],
                    "link": entry.get('link', ''),
                    "immagine": estrai_immagine(entry),
                })
    print(f"   Raccolti {len(articoli)} articoli dal web.")
    return articoli


def genera_contenuti_con_gemini(articoli):
    print("2. Gemini sta preparando la brochure approfondita e il copione lungo del podcast...")
    client_ai = genai.Client(api_key=GEMINI_API_KEY)

    testo_input = json.dumps(articoli, ensure_ascii=False, indent=2)
    prompt = f"""
Sei il direttore di una rassegna stampa mattutina approfondita in formato app mobile + podcast audio.
Analizza queste notizie raccolte dai feed RSS e restituisci ESCLUSIVAMENTE un JSON valido (senza markdown ```json intorno) con questa struttura esatta:

{{
  "titolo_edizione": "Briefing del Mattino",
  "sottotitolo": "Breve frase riassuntiva della giornata (max 15 parole)",
  "sezioni": [
    {{
      "nome": "Economia e Mercati",
      "aperta_default": true,
      "notizie": [
        {{
          "titolo": "Titolo chiaro e informativo",
          "riassunto": "4-6 righe dettagliate: fatti, numeri, aziende/istituzioni coinvolte e contesto completo.",
          "approfondimento": "2-3 righe di analisi: perché conta, impatti sui mercati o sull'economia reale, cosa aspettarsi nei prossimi giorni.",
          "immagine": "URL esatto dell'immagine dell'articolo originale (o stringa vuota se assente)",
          "link": "URL esatto dell'articolo originale"
        }}
      ]
    }},
    {{
      "nome": "Politica Italiana ed Estera",
      "aperta_default": true,
      "notizie": []
    }},
    {{
      "nome": "Altre Notizie e Cronaca (Approfondimenti)",
      "aperta_default": false,
      "notizie": []
    }}
  ],
  "copione_podcast": "Testo discorsivo in italiano naturale, stile conduttore radiofonico autorevole ma fluido e coinvolgente. Lungo circa 1400-1700 parole (8-10 minuti di ascolto). Strutturalo con una breve introduzione, poi approfondisci bene tutte le notizie di Economia, Mercati e Politica italiana/estera spiegando il contesto e il perché contano, infine fai una rapida carrellata finale sulle altre notizie e chiudi con un saluto. Nessun asterisco, nessun simbolo strano, nessun markdown: solo testo pulito con buona punteggiatura per una lettura vocale naturale."
}}

Regole editoriali:
- Economia e Mercati (aperta_default: true): inserisci 5-6 notizie ben approfondite.
- Politica Italiana ed Estera (aperta_default: true): inserisci 5-6 notizie ben approfondite.
- Altre Notizie e Cronaca (aperta_default: false): inserisci 5-6 notizie secondarie o di cronaca rilevanti (saranno nascoste in un menu a tendina che l'utente può aprire se vuole approfondire).
- Mantieni sempre i link e gli URL delle immagini originali quando presenti.

Notizie di oggi:
{testo_input}
"""

    modelli_da_provare = ["gemini-3.5-flash-lite", "gemini-2.5-flash-lite", "gemini-2.5-flash"]

    for modello in modelli_da_provare:
        for tentativo in range(2):
            try:
                print(f"   Tento con {modello} (tentativo {tentativo + 1})...")
                risposta = client_ai.models.generate_content(
                    model=modello,
                    contents=prompt,
                    config={"response_mime_type": "application/json"},
                )
                return json.loads(risposta.text)
            except Exception as e:
                print(f"   Errore con {modello}: {e}. Attendo 5 secondi...")
                time.sleep(5)

    raise RuntimeError("Tutti i modelli Gemini sono temporaneamente non disponibili.")


async def genera_podcast_mp3(testo_copione, percorso_mp3):
    print("3. Genero il file audio MP3 del podcast (potrebbe richiedere 20-30 secondi)...")
    comunicazione = edge_tts.Communicate(testo_copione, VOCE_PODCAST, rate="+2%")
    await comunicazione.save(percorso_mp3)
    print(f"   Podcast salvato in: {percorso_mp3}")


def genera_html(dati):
    print("4. Costruisco la mini web app mobile con sezioni a tendina (index.html)...")
    data_oggi = datetime.now().strftime("%d %B %Y")

    blocchi_sezioni = ""
    for sez in dati.get("sezioni", []):
        notizie = sez.get("notizie", [])
        open_attr = "open" if sez.get("aperta_default", True) else ""
        cards_html = ""
        for n in notizie:
            img_tag = (
                f'<img src="{n["immagine"]}" alt="foto notizia" loading="lazy">'
                if n.get("immagine")
                else ""
            )
            approf_tag = (
                f'<div class="approfondimento"><strong>Analisi e impatto:</strong> {n["approfondimento"]}</div>'
                if n.get("approfondimento")
                else ""
            )
            link_tag = (
                f'<a class="fonte" href="{n["link"]}" target="_blank">Leggi articolo completo →</a>'
                if n.get("link")
                else ""
            )
            cards_html += f"""
            <article class="card">
                {img_tag}
                <div class="card-body">
                    <h3>{n.get("titolo", "")}</h3>
                    <p>{n.get("riassunto", "")}</p>
                    {approf_tag}
                    {link_tag}
                </div>
            </article>
            """

        blocchi_sezioni += f"""
        <details class="sezione-tendina" {open_attr}>
            <summary>
                <span class="titolo-sez">{sez.get("nome", "")}</span>
                <span class="badge">{len(notizie)} notizie</span>
            </summary>
            <div class="contenuto-sezione">
                {cards_html}
            </div>
        </details>
        """

    html = f"""<!DOCTYPE html>
<html lang="it">
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <title>{dati.get("titolo_edizione", "Briefing del Mattino")}</title>
    <style>
        :root {{ --bg: #0f172a; --card: #1e293b; --text: #f8fafc; --muted: #94a3b8; --accent: #38bdf8; --border: #334155; }}
        * {{ box-sizing: border-box; margin: 0; padding: 0; }}
        body {{ font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif; background: var(--bg); color: var(--text); line-height: 1.55; padding-bottom: 50px; }}
        .player-sticky {{ position: sticky; top: 0; z-index: 100; background: rgba(15, 23, 42, 0.96); backdrop-filter: blur(12px); border-bottom: 1px solid var(--border); padding: 14px 16px; }}
        .player-title {{ font-size: 0.85rem; color: var(--accent); font-weight: 600; margin-bottom: 8px; display: flex; justify-content: space-between; }}
        audio {{ width: 100%; height: 38px; border-radius: 20px; }}
        .speed-btns {{ margin-top: 8px; display: flex; gap: 8px; flex-wrap: wrap; }}
        .speed-btns button {{ background: var(--border); color: var(--text); border: none; padding: 5px 11px; border-radius: 12px; font-size: 0.78rem; cursor: pointer; }}
        .container {{ max-width: 700px; margin: 0 auto; padding: 16px; }}
        header {{ margin: 12px 0 22px; }}
        header h1 {{ font-size: 1.75rem; line-height: 1.2; }}
        header p {{ color: var(--muted); font-size: 0.95rem; margin-top: 6px; }}

        .sezione-tendina {{ margin-bottom: 18px; border-radius: 14px; border: 1px solid var(--border); background: rgba(30, 41, 59, 0.45); overflow: hidden; }}
        .sezione-tendina summary {{ list-style: none; cursor: pointer; padding: 15px 16px; display: flex; justify-content: space-between; align-items: center; background: #1e293b; user-select: none; }}
        .sezione-tendina summary::-webkit-details-marker {{ display: none; }}
        .titolo-sez {{ font-size: 1.08rem; font-weight: 700; color: var(--accent); display: flex; align-items: center; gap: 8px; }}
        .titolo-sez::before {{ content: "▸"; display: inline-block; transition: transform 0.2s ease; color: var(--accent); }}
        .sezione-tendina[open] .titolo-sez::before {{ transform: rotate(90deg); }}
        .badge {{ font-size: 0.75rem; background: rgba(56, 189, 248, 0.15); color: #bae6fd; padding: 3px 9px; border-radius: 999px; font-weight: 600; }}
        .contenuto-sezione {{ padding: 14px; }}

        .card {{ background: var(--card); border-radius: 12px; overflow: hidden; margin-bottom: 14px; border: 1px solid var(--border); }}
        .card:last-child {{ margin-bottom: 0; }}
        .card img {{ width: 100%; max-height: 230px; object-fit: cover; display: block; }}
        .card-body {{ padding: 16px; }}
        .card-body h3 {{ font-size: 1.08rem; margin-bottom: 9px; line-height: 1.3; }}
        .card-body p {{ font-size: 0.94rem; color: #e2e8f0; }}
        .approfondimento {{ margin-top: 12px; padding: 11px 12px; background: rgba(56, 189, 248, 0.1); border-left: 3px solid var(--accent); border-radius: 6px; font-size: 0.88rem; color: #e0f2fe; }}
        .fonte {{ display: inline-block; margin-top: 11px; color: var(--accent); text-decoration: none; font-size: 0.84rem; font-weight: 600; }}
    </style>
</head>
<body>
    <div class="player-sticky">
        <div class="player-title">
            <span>🎙️ Podcast del Mattino</span>
            <span>{data_oggi}</span>
        </div>
        <audio id="podcast" controls preload="metadata">
            <source src="podcast.mp3" type="audio/mpeg">
        </audio>
        <div class="speed-btns">
            <button onclick="document.getElementById('podcast').playbackRate=1">1x</button>
            <button onclick="document.getElementById('podcast').playbackRate=1.25">1.25x</button>
            <button onclick="document.getElementById('podcast').playbackRate=1.5">1.5x</button>
            <button onclick="document.getElementById('podcast').currentTime-=15">-15s</button>
            <button onclick="document.getElementById('podcast').currentTime+=15">+15s</button>
        </div>
    </div>

    <div class="container">
        <header>
            <h1>{dati.get("titolo_edizione", "Briefing del Mattino")}</h1>
            <p>{dati.get("sottotitolo", "")}</p>
        </header>
        {blocchi_sezioni}
    </div>
</body>
</html>
"""
    percorso_html = os.path.join(CARTELLA_WEB, "index.html")
    with open(percorso_html, "w", encoding="utf-8") as f:
        f.write(html)
    print(f"   Web app salvata in: {percorso_html}")


async def main():
    articoli = raccogli_notizie()
    dati = genera_contenuti_con_gemini(articoli)
    await genera_podcast_mp3(dati.get("copione_podcast", ""), os.path.join(CARTELLA_WEB, "podcast.mp3"))
    genera_html(dati)
    print("\nFATTO! Apri 'web_app/index.html' con il browser per provare la nuova versione!")


if __name__ == "__main__":
    asyncio.run(main())