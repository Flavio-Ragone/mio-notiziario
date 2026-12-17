import os
import json
import time
import asyncio
from datetime import datetime
from urllib.parse import urlparse, parse_qs
import fitz  # libreria pymupdf
import feedparser
import edge_tts
from google import genai
from telethon import TelegramClient
from telethon.sessions import StringSession

# --- CONFIGURAZIONE (usa i Secrets di GitHub) ---
API_ID = int(os.environ['TG_API_ID'])
API_HASH = os.environ['TG_API_HASH']
STRING_SESSION = os.environ['TG_STRING_SESSION']
GEMINI_API_KEY = os.environ['GEMINI_API_KEY']

client = TelegramClient(StringSession(STRING_SESSION), API_ID, API_HASH)

CANALE_ORIGINE = 'Edicola Download'
TESTO_BOTTONE_GIORNALE = 'Il Sole 24ore'
CARTELLA_DESTINAZIONE = './giornali_oggi'
CARTELLA_WEB_POMERIGGIO = './ed-pomeriggio-7b3c9e1a'
VOCE_PODCAST = 'it-IT-GiuseppeNeural'

FEED_IMMAGINI = [
    "https://www.ilsole24ore.com/rss/economia.xml",
    "https://www.ilsole24ore.com/rss/finanza.xml",
    "https://www.ansa.it/sito/notizie/politica/politica_rss.xml",
    "https://www.ansa.it/sito/notizie/mondo/mondo_rss.xml",
]

os.makedirs(CARTELLA_DESTINAZIONE, exist_ok=True)
os.makedirs(CARTELLA_WEB_POMERIGGIO, exist_ok=True)


def raccogli_immagini_rss():
    print("   Raccolgo immagini pertinenti dai feed RSS...")
    lista = []
    for url in FEED_IMMAGINI:
        feed = feedparser.parse(url)
        for entry in feed.entries[:8]:
            img = ''
            if 'media_content' in entry and entry.media_content:
                img = entry.media_content[0].get('url', '')
            elif 'enclosures' in entry and entry.enclosures:
                for enc in entry.enclosures:
                    if enc.get('type', '').startswith('image'):
                        img = enc.get('href', '')
                        break
            elif 'media_thumbnail' in entry and entry.media_thumbnail:
                img = entry.media_thumbnail[0].get('url', '')
            if img:
                lista.append({
                    "titolo": entry.get('title', '').strip(),
                    "immagine": img,
                })
    return lista


def genera_contenuti_da_giornale(testo_ridotto):
    print("9. Gemini sta preparando la brochure approfondita con immagini e il copione del podcast...")
    client_ai = genai.Client(api_key=GEMINI_API_KEY)
    immagini_disponibili = json.dumps(raccogli_immagini_rss(), ensure_ascii=False)

    prompt = f"""
Sei il direttore di una rassegna stampa pomeridiana approfondita basata su Il Sole 24 Ore, in formato app mobile + podcast audio.
Analizza il testo del quotidiano e restituisci ESCLUSIVAMENTE un JSON valido (senza markdown ```json intorno) con questa struttura esatta:

{{
  "titolo_edizione": "Edizione del Pomeriggio",
  "sottotitolo": "Breve frase riassuntiva dell'edizione de Il Sole 24 Ore (max 15 parole)",
  "sezioni": [
    {{
      "nome": "Economia e Mercati",
      "aperta_default": true,
      "notizie": [
        {{
          "titolo": "Titolo chiaro e informativo",
          "riassunto": "4-6 righe dettagliate: fatti, numeri, aziende/istituzioni coinvolte e contesto completo.",
          "approfondimento": "2-3 righe di analisi: perché conta, impatti sui mercati o sull'economia reale, cosa aspettarsi nei prossimi giorni.",
          "immagine": "URL esatto preso dalla lista 'Immagini disponibili' se pertinente alla notizia, altrimenti stringa vuota"
        }}
      ]
    }},
    {{
      "nome": "Politica Italiana ed Estera",
      "aperta_default": true,
      "notizie": []
    }},
    {{
      "nome": "Notizie Locali e Altri Titoli",
      "aperta_default": false,
      "notizie": []
    }}
  ],
  "copione_podcast": "Testo discorsivo in italiano naturale, stile conduttore radiofonico autorevole ma fluido e coinvolgente. Lungo circa 1400-1700 parole (8-10 minuti di ascolto). Approfondisci bene le notizie di Economia, Mercati e Politica italiana/estera, poi una rapida carrellata finale sugli altri titoli. Nessun asterisco, nessun simbolo strano, nessun markdown: solo testo pulito per lettura vocale."
}}

Regole editoriali:
- Economia e Mercati (aperta_default: true): 5-6 notizie ben approfondite.
- Politica Italiana ed Estera (aperta_default: true): 5-6 notizie ben approfondite.
- Notizie Locali e Altri Titoli (aperta_default: false): 3-5 titoli essenziali, escludendo cronaca nera o pettegolezzi.
- Per il campo 'immagine', usa SOLO URL esatti presenti nella lista 'Immagini disponibili' se attinenti; se non c'è nulla di pertinente lascia "".

Testo del giornale:
{testo_ridotto}

Immagini disponibili dai feed RSS:
{immagini_disponibili}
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
    print("10. Genero il file audio MP3 del podcast pomeridiano...")
    comunicazione = edge_tts.Communicate(testo_copione, VOCE_PODCAST, rate="+2%")
    await comunicazione.save(percorso_mp3)
    print(f"    Podcast salvato in: {percorso_mp3}")


def genera_html(dati):
    print("11. Costruisco la mini web app pomeridiana (index.html)...")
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
            cards_html += f"""
            <article class="card">
                {img_tag}
                <div class="card-body">
                    <h3>{n.get("titolo", "")}</h3>
                    <p>{n.get("riassunto", "")}</p>
                    {approf_tag}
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
    <title>{dati.get("titolo_edizione", "Edizione del Pomeriggio")}</title>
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
    </style>
</head>
<body>
    <div class="player-sticky">
        <div class="player-title">
            <span>🎙️ Podcast del Pomeriggio</span>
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
            <h1>{dati.get("titolo_edizione", "Edizione del Pomeriggio")}</h1>
            <p>{dati.get("sottotitolo", "")}</p>
        </header>
        {blocchi_sezioni}
    </div>
</body>
</html>
"""
    percorso_html = os.path.join(CARTELLA_WEB_POMERIGGIO, "index.html")
    with open(percorso_html, "w", encoding="utf-8") as f:
        f.write(html)
    print(f"    Web app pomeridiana salvata in: {percorso_html}")


async def estrai_e_scarica():
    print(f"1. Cerco il canale '{CANALE_ORIGINE}' tra le tue chat...")
    canale_trovato = None
    async for dialog in client.iter_dialogs():
        if CANALE_ORIGINE.lower() in (dialog.name or '').lower():
            canale_trovato = dialog.entity
            print(f"   Trovato canale: '{dialog.name}' (ID: {dialog.id})")
            break

    if not canale_trovato:
        print(f"STOP: Non ho trovato nessun canale con '{CANALE_ORIGINE}' nel nome.")
        return

    print(f"2. Cerco l'ultimo post con i bottoni su '{canale_trovato.title}'...")
    link_bot = None

    try:
        async for msg in client.iter_messages(canale_trovato, limit=15):
            if msg.buttons:
                for riga in msg.buttons:
                    for bottone in riga:
                        testo = bottone.text or ''
                        if TESTO_BOTTONE_GIORNALE.lower() in testo.lower():
                            print(f"   Trovato bottone: '{testo}' | url: {bottone.url}")
                            if bottone.url:
                                link_bot = bottone.url
                                break
                    if link_bot:
                        break
            if link_bot:
                break
    except Exception as e:
        print(f"ERRORE leggendo il canale: {e}")
        return

    if not link_bot:
        print("STOP: Non ho trovato nessun bottone con 'Il Sole 24ore' negli ultimi 15 messaggi.")
        return

    parsed = urlparse(link_bot)
    bot_username = parsed.path.strip('/')
    start_param = parse_qs(parsed.query).get('start', [''])[0]
    comando = f"/start {start_param}".strip()
    print(f"3. Invio '{comando}' a @{bot_username}...")

    try:
        async with client.conversation(bot_username, timeout=60) as conv:
            await conv.send_message(comando)
            risposta = await conv.get_response()
            print(f"4. Risposta ricevuta dal bot:\n{risposta.text}\n---")

            trovato_download = False
            if risposta.buttons:
                for riga in risposta.buttons:
                    for bottone in riga:
                        if 'DOWNLOAD' in (bottone.text or '').upper():
                            print(f"5. Clicco su '{bottone.text}'...")
                            await bottone.click()
                            trovato_download = True
                            break
                    if trovato_download:
                        break

            if not trovato_download:
                print("STOP: Non ho trovato il bottone 'DOWNLOAD FILE'.")
                return

            print("6. In attesa del file PDF dal bot (fino a 60 secondi)...")
            msg_file = await conv.get_response()
            if not msg_file.file:
                print(f"STOP: Il bot non ha mandato un file. Ha scritto:\n{msg_file.text}")
                return

            nome_file = msg_file.file.name or "giornale_oggi.pdf"
            percorso = os.path.join(CARTELLA_DESTINAZIONE, nome_file)
            print(f"7. Sto scaricando {nome_file}...")
            await msg_file.download_media(file=percorso)
            print(f"\nFATTO! File salvato in: {percorso}")

            # 8. Estrazione del testo dal PDF (prime 25 pagine per velocità)
            print("8. Estraggo il testo dal PDF...")
            doc = fitz.open(percorso)
            testo_giornale = ""
            for i, pagina in enumerate(doc):
                if i >= 25:
                    break
                testo_giornale += pagina.get_text("text") + "\n"
            doc.close()

            testo_ridotto = testo_giornale[:120000]
            print(f"   Estratti circa {len(testo_ridotto)} caratteri.")

            dati = genera_contenuti_da_giornale(testo_ridotto)
            await genera_podcast_mp3(
                dati.get("copione_podcast", ""),
                os.path.join(CARTELLA_WEB_POMERIGGIO, "podcast.mp3"),
            )
            genera_html(dati)
            print("\nTUTTO PRONTO! Edizione pomeridiana generata in", CARTELLA_WEB_POMERIGGIO)

    except Exception as e:
        print(f"ERRORE durante l'esecuzione: {e}")


with client:
    client.loop.run_until_complete(estrai_e_scarica())
