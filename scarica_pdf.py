import os
import io
import re
import json
import time
import html
import base64
import requests
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
import pymupdf as fitz
from PIL import Image
from google import genai
from google.genai import types

MAX_PAGINE = None  # Elabora TUTTE le pagine del PDF


def carica_chiavi_locali(nome_file='chiavi.txt'):
    cartella_script = os.path.dirname(os.path.abspath(__file__))
    percorso = os.path.join(cartella_script, nome_file)
    if os.path.exists(percorso):
        with open(percorso, 'r', encoding='utf-8') as f:
            for riga in f:
                riga = riga.strip()
                if riga and not riga.startswith('#') and '=' in riga:
                    chiave, valore = riga.split('=', 1)
                    os.environ.setdefault(chiave.strip(), valore.strip())


carica_chiavi_locali()

if 'GEMINI_API_KEY' not in os.environ or not os.environ['GEMINI_API_KEY'].strip():
    raise EnvironmentError(
        "GEMINI_API_KEY non trovata! Assicurati che sia presente in chiavi.txt o nelle variabili d'ambiente."
    )

CARTELLA_BASE = os.path.dirname(os.path.abspath(__file__))
GEMINI_API_KEY = os.environ['GEMINI_API_KEY']
GROQ_API_KEY = os.environ.get('GROQ_API_KEY', '').strip()
OPENROUTER_API_KEY = os.environ.get('OPENROUTER_API_KEY', '').strip()
CARTELLA_PDF = os.path.join(CARTELLA_BASE, 'giornali_oggi')
PERCORSO_PDF = os.path.join(CARTELLA_PDF, 'sole_oggi.pdf')
FILE_TESTATA = os.path.join(CARTELLA_PDF, 'testata_oggi.txt')
CARTELLA_WEB = os.path.join(CARTELLA_BASE, 'ed-pomeriggio-7b3c9e1a')
CARTELLA_IMG = os.path.join(CARTELLA_WEB, 'img')
CARTELLA_PAGINE = os.path.join(CARTELLA_WEB, 'pagine')
NOME_COPERTINA = 'copertina.jpg'
MAX_WORKERS = 4  # Numero di pagine elaborate contemporaneamente

os.makedirs(CARTELLA_WEB, exist_ok=True)
os.makedirs(CARTELLA_IMG, exist_ok=True)
os.makedirs(CARTELLA_PAGINE, exist_ok=True)


def leggi_testata_corrente():
    if os.path.exists(FILE_TESTATA):
        with open(FILE_TESTATA, 'r', encoding='utf-8') as f:
            parti = f.read().strip().split('|')
            if len(parti) == 2:
                return parti[0], parti[1]
    return "Il Sole 24 Ore", "Il_Sole_24_Ore.pdf"


NOME_TESTATA, NOME_PDF_DOWNLOAD = leggi_testata_corrente()


def trova_modelli_gemini_piu_recenti(client_ai):
    """Interroga le API di Google una volta sola e restituisce i modelli Flash più aggiornati."""
    trovati = []
    try:
        for m in client_ai.models.list():
            nome = getattr(m, "name", "").replace("models/", "")
            if nome.startswith("gemini-") and "flash" in nome:
                if any(x in nome for x in ("audio", "tts", "embedding", "live", "image")):
                    continue
                trovati.append(nome)
    except Exception as e:
        print(f"   Avviso: impossibile listare i modelli ({e}), uso il fallback.")

    if not trovati:
        return ["gemini-2.5-flash", "gemini-2.5-flash-lite"]

    def chiave_ordine(nome):
        match = re.search(r"gemini-(\d+(?:\.\d+)?)", nome)
        versione = float(match.group(1)) if match else 0.0
        is_lite = 1 if "lite" in nome else 0
        return (versione, -is_lite)

    trovati = sorted(set(trovati), key=chiave_ordine, reverse=True)
    scelti = trovati[:3]
    print(f"   Modelli Gemini rilevati (dal più recente): {scelti}")
    return scelti


def pulisci_e_parse_json(testo):
    """Rimuove eventuali blocchi ```json ... ``` e converte in dict Python."""
    pulito = (testo or "").strip()
    if pulito.startswith("```"):
        pulito = re.sub(r"^```(?:json)?\s*", "", pulito)
        pulito = re.sub(r"\s*```$", "", pulito)
    return json.loads(pulito)


def svuota_cartella_file(percorso_cartella):
    """Rimuove solo i file (non eventuali sottocartelle) da una cartella."""
    for nome in os.listdir(percorso_cartella):
        percorso = os.path.join(percorso_cartella, nome)
        if os.path.isfile(percorso):
            try:
                os.remove(percorso)
            except OSError as e:
                print(f"   Avviso: impossibile rimuovere {percorso}: {e}")


def renderizza_pagina_jpeg(pagina, zoom=1.15):
    """Renderizza la pagina PDF come immagine PIL e JPEG bytes leggeri per l'AI."""
    pix = pagina.get_pixmap(matrix=fitz.Matrix(zoom, zoom), alpha=False)
    img = Image.open(io.BytesIO(pix.tobytes("png")))
    buffer = io.BytesIO()
    img.save(buffer, format="JPEG", quality=82)
    return img, buffer.getvalue()


def ritaglia_con_coordinate(img_pil, box_2d, percorso_salvataggio, margine_pct=0.015):
    """Ritaglia la foto o il grafico usando le coordinate normalizzate [ymin, xmin, ymax, xmax] (0-1000)."""
    try:
        if not isinstance(box_2d, list) or len(box_2d) != 4:
            return False
        ymin, xmin, ymax, xmax = box_2d
        w, h = img_pil.size

        x1 = int((xmin / 1000.0) * w)
        y1 = int((ymin / 1000.0) * h)
        x2 = int((xmax / 1000.0) * w)
        y2 = int((ymax / 1000.0) * h)

        mx = int(w * margine_pct)
        my = int(h * margine_pct)
        x1 = max(0, x1 - mx)
        y1 = max(0, y1 - my)
        x2 = min(w, x2 + mx)
        y2 = min(h, y2 + my)

        if (x2 - x1) < 100 or (y2 - y1) < 75:
            return False

        ritaglio = img_pil.crop((x1, y1, x2, y2))
        ritaglio.save(percorso_salvataggio, format="JPEG", quality=88)
        return True
    except Exception as e:
        print(f"   Errore durante il ritaglio: {e}")
        return False


def estrai_pagine_pdf(percorso_pdf, max_pagine=MAX_PAGINE):
    print(f"1. Apro {percorso_pdf}: estraggo copertina, anteprime pagina e testo...")
    doc = fitz.open(percorso_pdf)
    try:
        doc[0].get_pixmap(matrix=fitz.Matrix(1.5, 1.5)).save(os.path.join(CARTELLA_WEB, NOME_COPERTINA))

        pagine = []
        for i, pagina in enumerate(doc):
            if max_pagine is not None and i >= max_pagine:
                break
            num = i + 1

            nome_pag_img = f"pag_{num}.jpg"
            percorso_pag_img = os.path.join(CARTELLA_PAGINE, nome_pag_img)
            pagina.get_pixmap(matrix=fitz.Matrix(1.15, 1.15)).save(percorso_pag_img)

            img_pil, jpeg_bytes = renderizza_pagina_jpeg(pagina, zoom=1.15)

            blocchi = pagina.get_text("blocks")
            testo_pulito = "\n".join(
                b[4].strip() for b in blocchi if len(b[4].strip()) > 15
            )
            if testo_pulito:
                pagine.append({
                    "numero": num,
                    "testo": testo_pulito[:16000],
                    "img_pil": img_pil,
                    "jpeg_bytes": jpeg_bytes,
                    "anteprima_pagina": f"pagine/{nome_pag_img}",
                })
    finally:
        doc.close()

    print(f"   Estratte {len(pagine)} pagine pronte per l'analisi visiva AI.")
    return pagine


def chiama_fallback_openai_compat(url, api_key, modello, prompt, jpeg_bytes, nome_provider):
    """Chiama Groq o OpenRouter (API compatibile OpenAI) inviando immagine + prompt."""
    b64_img = base64.b64encode(jpeg_bytes).decode("utf-8")
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
    }
    payload = {
        "model": modello,
        "response_format": {"type": "json_object"},
        "messages": [
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": prompt},
                    {
                        "type": "image_url",
                        "image_url": {"url": f"data:image/jpeg;base64,{b64_img}"},
                    },
                ],
            }
        ],
    }
    resp = requests.post(url, headers=headers, json=payload, timeout=45)
    resp.raise_for_status()
    contenuto = resp.json()["choices"][0]["message"]["content"]
    print(f"   -> Risposta ottenuta tramite fallback {nome_provider} ({modello})")
    return pulisci_e_parse_json(contenuto)


def rielabora_pagina_con_gemini(client_ai, modelli, num_pagina, testo_pagina, jpeg_bytes, nome_testata):
    prompt = f"""
Sei il redattore capo di un'edizione digitale mobile e desktop di {nome_testata}.
Ti fornisco sia l'IMMAGINE della PAGINA {num_pagina} sia il testo estratto come supporto.

Compiti:
1. Valuta se la pagina è SOLO pubblicità, indice o vuota. In quel caso restituisci `"salta_pagina": true` e `"articoli": []`.
2. Converti gli articoli in schede ordinate esattamente secondo l'impaginazione e l'importanza visiva della pagina. Non inventare nulla e non omettere cifre, percentuali, nomi, aziende o date chiave.
3. Per ogni articolo fornisci 3 parti per il carosello orizzontale:
   - `"sintesi"`: 3-4 frasi chiare e complete con il fatto principale.
   - `"dati_chiave"`: lista di 0-4 oggetti con dati REALI presenti nell'articolo (percentuali, importi, variazioni, date chiave). Ogni oggetto DEVE avere:
     * `"valore"`: breve (es. "+3,2%", "€ 4,5 mld", "2027")
     * `"label"`: etichetta di 2-4 parole (es. "Crescita annua PIL")
     * `"spiegazione"`: 1-2 frasi complete che spiegano cosa significa quel numero nel contesto.
     Se l'articolo NON contiene veri dati quantitativi, lascia `"dati_chiave": []`. Non mettere mai parole o riempitivi a caso.
   - `"approfondimento"`: un paragrafo ben scritto che spiega dettagli, retroscena, contesto o conseguenze.
4. **RITAGLIO IMMAGINI / GRAFICI**: se un articolo è accompagnato da una foto editoriale, un grafico o una tabella leggibile (NON loghi, NON icone minuscole, NON pubblicità), restituisci le coordinate esatte `[ymin, xmin, ymax, xmax]` (scala 0-1000) in `"immagine_box"` e una breve didascalia in `"immagine_didascalia"`. Se non c'è un'immagine rilevante per quell'articolo, metti `"immagine_box": null`.

Restituisci ESCLUSIVAMENTE un JSON valido con questa struttura:
{{
  "pagina": {num_pagina},
  "salta_pagina": false,
  "sezione": "Nome sezione (es. Prima Pagina, Economia, Mercati & Finanza, Norme & Tributi, Mondo...)",
  "articoli": [
    {{
      "occhiello": "Breve etichetta (es. Tassi, Borsa, Manovra)",
      "titolo": "Titolo fedele stile quotidiano",
      "sottotitolo": "Catenaccio in 1-2 righe",
      "tempo_lettura": "1 min",
      "sintesi": "Riassunto chiaro e completo in 3-4 frasi.",
      "dati_chiave": [
        {{
          "valore": "+2,4%",
          "label": "Crescita annua stimata",
          "spiegazione": "Trainata dall'export manifatturiero; stime precedenti ferme a +1,8%."
        }}
      ],
      "approfondimento": "Spiegazione estesa, contesto e impatti tratti dalla pagina.",
      "immagine_box": [120, 40, 420, 480],
      "immagine_didascalia": "Didascalia sintetica della foto o del grafico"
    }}
  ]
}}

Testo di supporto di Pagina {num_pagina}:
{testo_pagina}
"""
    for modello in modelli:
        for tentativo in range(2):
            try:
                risposta = client_ai.models.generate_content(
                    model=modello,
                    contents=[
                        types.Part.from_bytes(data=jpeg_bytes, mime_type="image/jpeg"),
                        prompt,
                    ],
                    config={"response_mime_type": "application/json"},
                )
                return pulisci_e_parse_json(risposta.text)
            except Exception as e:
                msg = str(e)
                if "404" in msg or "NOT_FOUND" in msg:
                    print(f"   [Pag {num_pagina}] Modello {modello} non disponibile, passo al successivo...")
                    break
                if "429" in msg or "RESOURCE_EXHAUSTED" in msg:
                    print(f"   [Pag {num_pagina}] Quota esaurita su {modello}, passo subito al prossimo provider...")
                    break
                attesa = 3 * (tentativo + 1)
                print(f"   [Pag {num_pagina}] Errore {modello} (t.{tentativo+1}): {e}. Riprovo tra {attesa}s...")
                time.sleep(attesa)

    if GROQ_API_KEY:
        try:
            print(f"   [Pag {num_pagina}] Gemini saturo, provo Groq Vision...")
            return chiama_fallback_openai_compat(
                url="[https://api.groq.com/openai/v1/chat/completions](https://api.groq.com/openai/v1/chat/completions)",
                api_key=GROQ_API_KEY,
                modello="meta-llama/llama-4-scout-17b-16e-instruct",
                prompt=prompt,
                jpeg_bytes=jpeg_bytes,
                nome_provider="Groq",
            )
        except Exception as e:
            print(f"   [Pag {num_pagina}] Fallback Groq fallito: {e}")

    if OPENROUTER_API_KEY:
        try:
            print(f"   [Pag {num_pagina}] Provo OpenRouter Vision...")
            return chiama_fallback_openai_compat(
                url="[https://openrouter.ai/api/v1/chat/completions](https://openrouter.ai/api/v1/chat/completions)",
                api_key=OPENROUTER_API_KEY,
                modello="meta-llama/llama-4-scout:free",
                prompt=prompt,
                jpeg_bytes=jpeg_bytes,
                nome_provider="OpenRouter",
            )
        except Exception as e:
            print(f"   [Pag {num_pagina}] Fallback OpenRouter fallito: {e}")

    return {"pagina": num_pagina, "salta_pagina": True, "sezione": f"Pagina {num_pagina}", "articoli": []}


def esc(testo):
    return html.escape(str(testo or ""))


def esc_js(testo):
    """Escape sicuro per stringhe dentro attributi HTML onclick='...'."""
    return html.escape(json.dumps(str(testo or ""), ensure_ascii=False), quote=True)


def genera_feed_html(pagine_elaborate, nome_testata, nome_pdf_download):
    print(f"3. Costruisco la web app ({CARTELLA_WEB}/index.html)...")
    data_oggi = datetime.now().strftime("%d %B %Y")

    top_5 = []
    for p in pagine_elaborate:
        if p.get("salta_pagina"):
            continue
        for art in p.get("articoli", []):
            if art.get("titolo"):
                top_5.append((p.get("pagina", 1), art.get("titolo", "")))
            if len(top_5) >= 5:
                break
        if len(top_5) >= 5:
            break

    top_5_html = "".join(
        f'<li><a href="#pag-{num}"><span class="t5-pag">P.{num}</span> {esc(titolo)}</a></li>'
        for num, titolo in top_5
    )

    nav_html = '<a href="#copertina" class="chip">Copertina</a>'
    nav_html += '<button class="chip chip-saved" id="btnFiltroSalvati" onclick="toggleFiltroSalvati()">🔖 Salvati (<span id="countSalvati">0</span>)</button>'
    feed_html = ""
    sezioni_viste = set()

    for p in pagine_elaborate:
        if p.get("salta_pagina"):
            continue
        num = p.get("pagina", "?")
        sezione_raw = p.get("sezione", f"Pagina {num}")
        sezione = esc(sezione_raw)
        articoli = p.get("articoli", [])
        anteprima_pag = p.get("anteprima_pagina", "")
        if not articoli:
            continue

        label_chip = f"P.{num}"
        if sezione not in sezioni_viste and isinstance(num, int) and num <= 10:
            sezioni_viste.add(sezione)
            label_chip = f"P.{num} · {sezione[:12]}"
        nav_html += f'<a href="#pag-{num}" class="chip">{label_chip}</a>'

        cards_html = ""
        for idx, art in enumerate(articoli):
            art_id = f"p{num}-a{idx}"
            evidenza_cls = "card-apertura" if idx == 0 else ""
            occhiello = esc(art.get("occhiello", ""))
            titolo_raw = art.get("titolo", "")
            titolo = esc(titolo_raw)
            sottotitolo = esc(art.get("sottotitolo", ""))
            tempo = esc(art.get("tempo_lettura", "1 min"))
            sintesi = esc(art.get("sintesi", ""))
            approfondimento = esc(art.get("approfondimento", ""))

            img_html = ""
            if art.get("immagine_file"):
                img_src = art["immagine_file"]
                didascalia_raw = art.get("immagine_didascalia", "")
                didascalia = esc(didascalia_raw)
                cap_html = f'<figcaption class="art-img-cap">{didascalia}</figcaption>' if didascalia else ""
                img_html = (
                    f'<figure class="art-img-wrap" onclick="apriModal({esc_js(img_src)}, {esc_js(didascalia_raw or titolo_raw)})">'
                    f'<img src="{img_src}" alt="{didascalia or titolo}" loading="lazy">'
                    f'{cap_html}'
                    f'</figure>'
                )

            dati_validi = [
                d for d in art.get("dati_chiave", [])
                if isinstance(d, dict) and d.get("valore") and (d.get("spiegazione") or d.get("label"))
            ]
            has_dati = len(dati_validi) > 0

            if has_dati:
                box_list = []
                for d in dati_validi:
                    valore = esc(d.get("valore", ""))
                    label = esc(d.get("label", ""))
                    spiegazione_raw = d.get("spiegazione", "")
                    spieg_html = f'<p class="dato-spieg">{esc(spiegazione_raw)}</p>' if spiegazione_raw else ""
                    box_list.append(
                        f'<div class="dato-box">'
                        f'<strong>{valore}</strong>'
                        f'<span class="dato-label">{label}</span>'
                        f'{spieg_html}'
                        f'</div>'
                    )
                dati_html = "".join(box_list)
                slide_dati_html = f"""
                        <div class="slide">
                            <span class="slide-label">2 / 3 · Numeri e fatti chiave</span>
                            <div class="dati-grid">{dati_html}</div>
                        </div>
                """
                tot_slide = 3
                label_approf = "3 / 3 · Approfondimento"
                dots_html = '<span class="dot active"></span><span class="dot"></span><span class="dot"></span>'
            else:
                slide_dati_html = ""
                tot_slide = 2
                label_approf = "2 / 2 · Approfondimento"
                dots_html = '<span class="dot active"></span><span class="dot"></span>'

            cards_html += f"""
            <article class="articolo {evidenza_cls}" data-id="{art_id}">
                <div class="art-meta">
                    <span class="meta-pag">PAG. {num}</span>
                    <span class="meta-sez">{sezione}</span>
                    {f'<span class="meta-tag">{occhiello}</span>' if occhiello else ''}
                    <span class="meta-time">⏱ {tempo}</span>
                    <button class="btn-save" onclick="toggleSalva('{art_id}', this)" title="Salva articolo">🔖</button>
                </div>
                <h2 class="art-titolo">{titolo}</h2>
                {f'<p class="art-sottotitolo">{sottotitolo}</p>' if sottotitolo else ''}
                {img_html}

                <div class="slider-wrapper">
                    <div class="slider" onscroll="aggiornaDots(this)">
                        <div class="slide">
                            <span class="slide-label">1 / {tot_slide} · In sintesi</span>
                            <p class="slide-testo">{sintesi}</p>
                        </div>
                        {slide_dati_html}
                        <div class="slide">
                            <span class="slide-label">{label_approf}</span>
                            <p class="slide-testo">{approfondimento}</p>
                        </div>
                    </div>
                    <div class="dots">
                        {dots_html}
                        <span class="swipe-hint">Scorri →</span>
                    </div>
                </div>
            </article>
            """

        btn_vedi_pag = (
            f'<button class="btn-vedi-pag" onclick="apriModal({esc_js(anteprima_pag)}, {esc_js(f"Pagina {num} · {sezione_raw}")})">👁 Vedi pagina {num}</button>'
            if anteprima_pag else ""
        )

        feed_html += f"""
        <section id="pag-{num}" class="pagina-blocco">
            <div class="testata-pagina">
                <div>
                    <span>Pagina {num}</span>
                    <strong>{sezione}</strong>
                </div>
                {btn_vedi_pag}
            </div>
            <div class="articoli-grid">
                {cards_html}
            </div>
        </section>
        """

    pagina_html = f"""<!DOCTYPE html>
<html lang="it" data-theme="light" data-view="mobile">
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0, maximum-scale=5.0">
    <title>{esc(nome_testata)} · Edizione Digitale ({data_oggi})</title>
    <style>
        :root[data-theme="light"] {{
            --bg: #f6e7dc;
            --surface: #fbf2ea;
            --surface-alt: #f0dfd1;
            --media-bg: #efe2d7;
            --text: #1c1917;
            --muted: #57534e;
            --accent: #b45309;
            --accent-bg: rgba(180, 83, 9, 0.1);
            --border: #d6c3b3;
            --rule: #1c1917;
        }}
        :root[data-theme="dark"] {{
            --bg: #0f1115;
            --surface: #171a21;
            --surface-alt: #1f242e;
            --media-bg: #0b0d12;
            --text: #f3f4f6;
            --muted: #9ca3af;
            --accent: #f59e0b;
            --accent-bg: rgba(245, 158, 11, 0.14);
            --border: #2a303c;
            --rule: #f59e0b;
        }}
        :root {{
            --font-scale: 1;
        }}
        * {{ box-sizing: border-box; margin: 0; padding: 0; }}
        html {{
            scroll-behavior: smooth;
            width: 100%;
            max-width: 100%;
            overflow-x: hidden;
            font-size: 16px;
        }}
        body {{
            width: 100%;
            max-width: 100%;
            overflow-x: hidden;
            background: var(--bg);
            color: var(--text);
            font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
            line-height: 1.55;
            padding-bottom: 60px;
            transition: background 0.2s, color 0.2s;
        }}
        .progress-bar {{
            position: fixed;
            top: 0;
            left: 0;
            height: 3px;
            background: var(--accent);
            width: 0%;
            z-index: 200;
            transition: width 0.08s linear;
        }}
        .topbar {{
            position: sticky;
            top: 0;
            z-index: 100;
            width: 100%;
            background: var(--bg);
            border-bottom: 2px solid var(--rule);
            padding: 10px 12px 8px;
        }}
        .topbar-inner {{
            width: 100%;
            max-width: 660px;
            margin: 0 auto;
            transition: max-width 0.25s ease;
        }}
        :root[data-view="desktop"] .topbar-inner,
        :root[data-view="desktop"] .container {{
            max-width: 1200px;
        }}
        .topbar-row {{
            display: flex;
            align-items: center;
            justify-content: space-between;
            gap: 8px;
            flex-wrap: wrap;
        }}
        .testata {{
            flex: 1 1 auto;
            min-width: 0;
        }}
        .testata h1 {{
            font-family: Georgia, "Times New Roman", serif;
            font-size: 1.25rem;
            letter-spacing: -0.2px;
            line-height: 1.1;
        }}
        .testata span {{
            font-size: 0.72rem;
            color: var(--muted);
            text-transform: uppercase;
            letter-spacing: 0.6px;
        }}
        .view-switch {{
            display: inline-flex;
            background: var(--surface);
            border: 1px solid var(--border);
            border-radius: 999px;
            padding: 2px;
            gap: 2px;
        }}
        .view-switch button {{
            border: none;
            background: transparent;
            color: var(--muted);
            font-size: 0.78rem;
            font-weight: 600;
            padding: 5px 10px;
            border-radius: 999px;
            cursor: pointer;
            transition: background 0.15s, color 0.15s;
        }}
        .view-switch button.active {{
            background: var(--accent);
            color: #fff;
        }}
        :root[data-theme="dark"] .view-switch button.active {{ color: #111827; }}
        .actions {{
            display: flex;
            align-items: center;
            gap: 6px;
            flex-wrap: wrap;
        }}
        .btn-icon {{
            background: var(--surface);
            color: var(--text);
            border: 1px solid var(--border);
            border-radius: 999px;
            padding: 6px 10px;
            font-size: 0.82rem;
            font-weight: 600;
            cursor: pointer;
        }}
        .btn-pdf {{
            background: var(--accent);
            color: #fff;
            text-decoration: none;
            font-weight: 700;
            font-size: 0.8rem;
            padding: 6px 12px;
            border-radius: 999px;
            white-space: nowrap;
        }}
        :root[data-theme="dark"] .btn-pdf {{ color: #111827; }}
        .nav-pagine {{
            display: flex;
            gap: 6px;
            overflow-x: auto;
            scrollbar-width: none;
            margin-top: 8px;
            padding-bottom: 2px;
        }}
        .nav-pagine::-webkit-scrollbar {{ display: none; }}
        .chip {{
            flex: 0 0 auto;
            font-size: 0.78rem;
            font-weight: 600;
            text-decoration: none;
            color: var(--text);
            background: var(--surface);
            border: 1px solid var(--border);
            padding: 5px 10px;
            border-radius: 999px;
            cursor: pointer;
        }}
        .chip-saved.active {{
            background: var(--accent);
            color: #fff;
            border-color: var(--accent);
        }}
        :root[data-theme="dark"] .chip-saved.active {{ color: #111827; }}
        .container {{
            width: 100%;
            max-width: 660px;
            margin: 0 auto;
            padding: 14px 12px;
            transition: max-width 0.25s ease;
        }}
        .hero-grid {{
            display: grid;
            grid-template-columns: 1fr;
            gap: 14px;
            margin-bottom: 22px;
        }}
        :root[data-view="desktop"] .hero-grid {{
            grid-template-columns: 320px 1fr;
            align-items: stretch;
        }}
        .copertina-box {{
            background: var(--surface);
            border: 1px solid var(--border);
            border-radius: 10px;
            padding: 12px;
            display: flex;
            align-items: center;
            gap: 14px;
            cursor: pointer;
        }}
        .copertina-box img {{
            width: 86px;
            border-radius: 4px;
            border: 1px solid var(--border);
            display: block;
        }}
        .copertina-info h3 {{
            font-family: Georgia, "Times New Roman", serif;
            font-size: 1.05rem;
            margin-bottom: 4px;
        }}
        .copertina-info p {{
            font-size: 0.85rem;
            color: var(--muted);
        }}
        .top5-box {{
            background: var(--surface);
            border: 1px solid var(--border);
            border-left: 4px solid var(--accent);
            border-radius: 10px;
            padding: 12px 14px;
        }}
        .top5-box h3 {{
            font-family: Georgia, "Times New Roman", serif;
            font-size: 1.05rem;
            margin-bottom: 8px;
        }}
        .top5-box ul {{ list-style: none; }}
        .top5-box li {{
            padding: 6px 0;
            border-bottom: 1px solid var(--border);
            font-size: 0.92rem;
        }}
        .top5-box li:last-child {{ border-bottom: none; }}
        .top5-box a {{
            color: var(--text);
            text-decoration: none;
        }}
        .t5-pag {{
            color: var(--accent);
            font-weight: 700;
            font-size: 0.78rem;
            margin-right: 4px;
        }}
        .testata-pagina {{
            display: flex;
            align-items: center;
            justify-content: space-between;
            border-top: 2px solid var(--rule);
            border-bottom: 1px solid var(--border);
            padding: 6px 2px;
            margin: 24px 0 14px;
            gap: 10px;
        }}
        .testata-pagina span {{
            font-size: 0.76rem;
            font-weight: 700;
            text-transform: uppercase;
            letter-spacing: 0.8px;
            color: var(--accent);
            margin-right: 8px;
        }}
        .testata-pagina strong {{
            font-family: Georgia, "Times New Roman", serif;
            font-size: 1.1rem;
        }}
        .btn-vedi-pag {{
            background: var(--surface);
            border: 1px solid var(--border);
            color: var(--text);
            font-size: 0.78rem;
            font-weight: 600;
            padding: 5px 10px;
            border-radius: 999px;
            cursor: pointer;
            white-space: nowrap;
        }}
        .articoli-grid {{
            display: grid;
            grid-template-columns: 1fr;
            gap: 16px;
        }}
        :root[data-view="desktop"] .articoli-grid {{
            grid-template-columns: repeat(2, 1fr);
            align-items: start;
        }}
        :root[data-view="desktop"] .card-apertura {{
            grid-column: span 2;
        }}
        .articolo {{
            background: var(--surface);
            border: 1px solid var(--border);
            border-radius: 8px;
            padding: 14px;
            min-width: 0;
        }}
        .card-apertura {{
            border-top: 3px solid var(--accent);
        }}
        .art-meta {{
            display: flex;
            align-items: center;
            gap: 7px;
            font-size: 0.74rem;
            text-transform: uppercase;
            letter-spacing: 0.4px;
            color: var(--muted);
            margin-bottom: 6px;
            flex-wrap: wrap;
        }}
        .meta-pag {{
            background: var(--accent-bg);
            color: var(--accent);
            font-weight: 700;
            padding: 2px 6px;
            border-radius: 4px;
        }}
        .meta-time {{ margin-left: auto; }}
        .btn-save {{
            background: none;
            border: none;
            font-size: 1rem;
            cursor: pointer;
            opacity: 0.4;
            transition: opacity 0.15s, transform 0.15s;
        }}
        .btn-save.saved {{ opacity: 1; transform: scale(1.15); }}
        .art-titolo {{
            font-family: Georgia, "Times New Roman", serif;
            font-size: calc(1.42rem * var(--font-scale));
            line-height: 1.25;
            margin-bottom: 8px;
        }}
        .art-sottotitolo {{
            font-size: calc(1rem * var(--font-scale));
            color: var(--muted);
            margin-bottom: 10px;
            font-weight: 500;
            line-height: 1.4;
        }}
        .art-img-wrap {{
            margin: 10px 0 12px;
            border-radius: 8px;
            overflow: hidden;
            background: var(--media-bg);
            border: 1px solid var(--border);
            padding: 6px;
            cursor: zoom-in;
            text-align: center;
        }}
        .art-img-wrap img {{
            max-width: 100%;
            max-height: 420px;
            width: auto;
            height: auto;
            object-fit: contain;
            display: block;
            margin: 0 auto;
            border-radius: 4px;
        }}
        .art-img-cap {{
            font-size: 0.82rem;
            color: var(--muted);
            text-align: left;
            padding: 6px 4px 2px;
            line-height: 1.35;
        }}
        .slider-wrapper {{
            border-top: 1px solid var(--border);
            padding-top: 10px;
        }}
        .slider {{
            display: flex;
            overflow-x: auto;
            scroll-snap-type: x mandatory;
            gap: 12px;
            scrollbar-width: none;
        }}
        .slider::-webkit-scrollbar {{ display: none; }}
        .slide {{
            flex: 0 0 100%;
            scroll-snap-align: start;
            background: var(--surface-alt);
            border-radius: 6px;
            padding: 12px;
        }}
        .slide-label {{
            display: block;
            font-size: 0.74rem;
            font-weight: 700;
            text-transform: uppercase;
            letter-spacing: 0.6px;
            color: var(--accent);
            margin-bottom: 8px;
        }}
        .slide-testo {{
            font-size: calc(1.04rem * var(--font-scale));
            line-height: 1.6;
        }}
        .dati-grid {{
            display: grid;
            grid-template-columns: repeat(auto-fit, minmax(180px, 1fr));
            gap: 10px;
        }}
        .dato-box {{
            background: var(--surface);
            border: 1px solid var(--border);
            border-left: 3px solid var(--accent);
            border-radius: 6px;
            padding: 10px 12px;
            display: flex;
            flex-direction: column;
            gap: 3px;
        }}
        .dato-box strong {{
            font-family: Georgia, "Times New Roman", serif;
            font-size: 1.3rem;
            color: var(--accent);
            line-height: 1.15;
        }}
        .dato-label {{
            font-size: 0.78rem;
            font-weight: 700;
            text-transform: uppercase;
            letter-spacing: 0.35px;
            color: var(--text);
        }}
        .dato-spieg {{
            font-size: 0.9rem;
            color: var(--muted);
            line-height: 1.42;
            margin-top: 2px;
        }}
        .dots {{
            display: flex;
            align-items: center;
            gap: 6px;
            margin-top: 9px;
        }}
        .dot {{
            width: 7px;
            height: 7px;
            border-radius: 50%;
            background: var(--border);
            transition: background 0.2s, width 0.2s;
        }}
        .dot.active {{
            width: 18px;
            border-radius: 4px;
            background: var(--accent);
        }}
        .swipe-hint {{
            margin-left: auto;
            font-size: 0.76rem;
            color: var(--muted);
        }}
        .modal {{
            display: none;
            position: fixed;
            inset: 0;
            z-index: 999;
            background: rgba(0, 0, 0, 0.92);
            align-items: center;
            justify-content: center;
            flex-direction: column;
            padding: 16px;
        }}
        .modal.open {{ display: flex; }}
        .modal img {{
            max-width: 100%;
            max-height: 84vh;
            object-fit: contain;
            border-radius: 6px;
            background: #fff;
        }}
        .modal-cap {{
            color: #e5e7eb;
            font-size: 0.88rem;
            margin-top: 10px;
            text-align: center;
            max-width: 680px;
        }}
        .modal-close {{
            position: fixed;
            top: 14px;
            right: 18px;
            font-size: 1.9rem;
            color: #fff;
            cursor: pointer;
            background: none;
            border: none;
        }}
        @media (max-width: 640px) {{
            .testata {{
                width: 100%;
                margin-bottom: 4px;
            }}
            .view-switch {{
                order: 2;
            }}
            .actions {{
                order: 3;
            }}
            :root[data-view="desktop"] .articoli-grid,
            :root[data-view="desktop"] .hero-grid {{
                grid-template-columns: 1fr;
            }}
            :root[data-view="desktop"] .card-apertura {{
                grid-column: span 1;
            }}
        }}
    </style>
</head>
<body>
    <div class="progress-bar" id="progressBar"></div>

    <header class="topbar">
        <div class="topbar-inner">
            <div class="topbar-row">
                <div class="testata">
                    <h1>{esc(nome_testata)}</h1>
                    <span>{data_oggi} · Edizione Digitale</span>
                </div>

                <div class="view-switch" title="Cambia modalità di lettura">
                    <button id="btnMobile" class="active" onclick="impostaVista('mobile')">📱 Mobile</button>
                    <button id="btnDesktop" onclick="impostaVista('desktop')">💻 PC</button>
                </div>

                <div class="actions">
                    <button class="btn-icon" onclick="cambiaFont(-0.08)" title="Riduci testo">A-</button>
                    <button class="btn-icon" onclick="cambiaFont(0.08)" title="Ingrandisci testo">A+</button>
                    <button class="btn-icon" id="themeBtn" onclick="toggleTheme()" title="Cambia tema">🌙</button>
                    <a href="{esc(nome_pdf_download)}" download class="btn-pdf">⬇ PDF</a>
                </div>
            </div>
            <nav class="nav-pagine">
                {nav_html}
            </nav>
        </div>
    </header>

    <main class="container">
        <div class="hero-grid">
            <section id="copertina" class="copertina-box" onclick="apriModal({esc_js(NOME_COPERTINA)}, {esc_js(f'Prima Pagina · {data_oggi}')})">
                <img src="{NOME_COPERTINA}" alt="Copertina del giornale">
                <div class="copertina-info">
                    <h3>Prima Pagina originale</h3>
                    <p>Tocca per ingrandire la copertina completa di oggi.</p>
                </div>
            </section>

            <section class="top5-box">
                <h3>Il giornale in 5 punti</h3>
                <ul>{top_5_html}</ul>
            </section>
        </div>

        {feed_html}
    </main>

    <div id="modalViewer" class="modal" onclick="if(event.target === this) chiudiModal()">
        <button class="modal-close" onclick="chiudiModal()">×</button>
        <img id="modalImg" src="" alt="Anteprima ingrandita">
        <div id="modalCap" class="modal-cap"></div>
    </div>

    <script>
        function aggiornaDots(slider) {{
            const idx = Math.round(slider.scrollLeft / slider.clientWidth);
            const dots = slider.parentElement.querySelectorAll('.dot');
            dots.forEach((d, i) => d.classList.toggle('active', i === idx));
        }}

        function apriModal(src, caption) {{
            document.getElementById('modalImg').src = src;
            document.getElementById('modalCap').textContent = caption || '';
            document.getElementById('modalViewer').classList.add('open');
        }}
        function chiudiModal() {{
            document.getElementById('modalViewer').classList.remove('open');
        }}
        document.addEventListener('keydown', (e) => {{
            if (e.key === 'Escape') chiudiModal();
        }});

        function applicaTema(tema) {{
            document.documentElement.setAttribute('data-theme', tema);
            document.getElementById('themeBtn').textContent = tema === 'dark' ? '☀️' : '🌙';
            localStorage.setItem('sole_tema', tema);
        }}
        function toggleTheme() {{
            const attuale = document.documentElement.getAttribute('data-theme') || 'light';
            applicaTema(attuale === 'light' ? 'dark' : 'light');
        }}

        function impostaVista(vista) {{
            document.documentElement.setAttribute('data-view', vista);
            document.getElementById('btnMobile').classList.toggle('active', vista === 'mobile');
            document.getElementById('btnDesktop').classList.toggle('active', vista === 'desktop');
            localStorage.setItem('sole_vista', vista);
        }}

        let fontScale = parseFloat(localStorage.getItem('sole_font') || '1');
        function cambiaFont(delta) {{
            fontScale = Math.min(1.32, Math.max(0.84, fontScale + delta));
            document.documentElement.style.setProperty('--font-scale', fontScale.toFixed(2));
            localStorage.setItem('sole_font', fontScale.toFixed(2));
        }}

        let salvati = JSON.parse(localStorage.getItem('sole_salvati') || '[]');
        let filtroSalvati = false;

        function aggiornaStatoSalvati() {{
            document.getElementById('countSalvati').textContent = salvati.length;
            document.querySelectorAll('.articolo').forEach(card => {{
                const id = card.getAttribute('data-id');
                const btn = card.querySelector('.btn-save');
                const isSaved = salvati.includes(id);
                if (btn) btn.classList.toggle('saved', isSaved);
                if (filtroSalvati) {{
                    card.style.display = isSaved ? '' : 'none';
                }} else {{
                    card.style.display = '';
                }}
            }});
            document.querySelectorAll('.pagina-blocco').forEach(sec => {{
                if (!filtroSalvati) {{
                    sec.style.display = '';
                }} else {{
                    const visibili = sec.querySelectorAll('.articolo:not([style*="display: none"])').length;
                    sec.style.display = visibili > 0 ? '' : 'none';
                }}
            }});
        }}

        function toggleSalva(id, btn) {{
            if (salvati.includes(id)) {{
                salvati = salvati.filter(x => x !== id);
            }} else {{
                salvati.push(id);
            }}
            localStorage.setItem('sole_salvati', JSON.stringify(salvati));
            aggiornaStatoSalvati();
        }}

        function toggleFiltroSalvati() {{
            filtroSalvati = !filtroSalvati;
            document.getElementById('btnFiltroSalvati').classList.toggle('active', filtroSalvati);
            aggiornaStatoSalvati();
        }}

        window.addEventListener('scroll', () => {{
            const h = document.documentElement;
            const perc = (h.scrollTop / (h.scrollHeight - h.clientHeight || 1)) * 100;
            document.getElementById('progressBar').style.width = perc + '%';
        }});

        applicaTema(localStorage.getItem('sole_tema') || 'light');
        const vistaSalvata = localStorage.getItem('sole_vista');
        const vistaIniziale = window.innerWidth <= 768 ? 'mobile' : (vistaSalvata || 'mobile');
        impostaVista(vistaIniziale);
        document.documentElement.style.setProperty('--font-scale', fontScale.toFixed(2));
        aggiornaStatoSalvati();
    </script>
</body>
</html>
"""
    percorso_html = os.path.join(CARTELLA_WEB, "index.html")
    with open(percorso_html, "w", encoding="utf-8") as f:
        f.write(pagina_html)
    print(f"FATTO! Apri {percorso_html} per vedere la nuova edizione digitale.")


def pdf_gia_scaricato_oggi(percorso_pdf):
    if not os.path.exists(percorso_pdf):
        return False
    if os.path.getsize(percorso_pdf) < 1_000_000:
        return False
    data_file = datetime.fromtimestamp(os.path.getmtime(percorso_pdf)).date()
    return data_file == datetime.now().date()


def main():
    if pdf_gia_scaricato_oggi(PERCORSO_PDF):
        print(f"0. PDF di oggi già presente in {PERCORSO_PDF}. Salto Telegram!")
    else:
        print("0. PDF di oggi non trovato (o non aggiornato). Avvio il download da Telegram...")
        from scarica_pdf import esegui_download
        esegui_download()

    nome_testata, nome_pdf_download = leggi_testata_corrente()
    print(f"   Testata attiva per oggi: {nome_testata} ({nome_pdf_download})")

    svuota_cartella_file(CARTELLA_IMG)
    svuota_cartella_file(CARTELLA_PAGINE)

    pagine = estrai_pagine_pdf(PERCORSO_PDF)
    client_ai = genai.Client(api_key=GEMINI_API_KEY)
    modelli = trova_modelli_gemini_piu_recenti(client_ai)

    print(f"2. Elaboro {len(pagine)} pagine in parallelo ({MAX_WORKERS} alla volta)...")

    def elabora_singola(p):
        num = p['numero']
        print(f"   Avvio pagina {num}...")
        risultato = rielabora_pagina_con_gemini(client_ai, modelli, num, p['testo'], p['jpeg_bytes'], nome_testata)
        risultato["anteprima_pagina"] = p.get("anteprima_pagina", "")
        if not risultato.get("salta_pagina"):
            for idx, art in enumerate(risultato.get("articoli", [])):
                box = art.get("immagine_box")
                if isinstance(box, list) and len(box) == 4:
                    nome_img = f"pag_{num}_art_{idx}.jpg"
                    percorso_img = os.path.join(CARTELLA_IMG, nome_img)
                    if ritaglia_con_coordinate(p['img_pil'], box, percorso_img):
                        art["immagine_file"] = f"img/{nome_img}"
        print(f"   Finita pagina {num}!")
        return num, risultato

    risultati_per_num = {}
    with ThreadPoolExecutor(max_workers=MAX_WORKERS) as executor:
        futures = [executor.submit(elabora_singola, p) for p in pagine]
        for fut in as_completed(futures):
            num, res = fut.result()
            risultati_per_num[num] = res

    pagine_elaborate = [risultati_per_num[p['numero']] for p in pagine]
    genera_feed_html(pagine_elaborate, nome_testata, nome_pdf_download)


if __name__ == "__main__":
    main()
