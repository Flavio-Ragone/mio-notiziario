import base64
import html
import io
import json
import os
import re
import time
from datetime import datetime

import pymupdf as fitz
import requests
from google import genai
from google.genai import types
from PIL import Image


def carica_chiavi_locali(nome_file="chiavi.txt"):
    cartella_script = os.path.dirname(os.path.abspath(__file__))
    percorso = os.path.join(cartella_script, nome_file)
    if os.path.exists(percorso):
        with open(percorso, "r", encoding="utf-8") as f:
            for riga in f:
                riga = riga.strip()
                if riga and not riga.startswith("#") and "=" in riga:
                    chiave, valore = riga.split("=", 1)
                    os.environ.setdefault(chiave.strip(), valore.strip())


carica_chiavi_locali()

CARTELLA_BASE = os.path.dirname(os.path.abspath(__file__))
GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY", "").strip()
GROQ_API_KEY = os.environ.get("GROQ_API_KEY", "").strip()
OPENROUTER_API_KEY = os.environ.get("OPENROUTER_API_KEY", "").strip()

if not (GEMINI_API_KEY or GROQ_API_KEY or OPENROUTER_API_KEY):
    raise EnvironmentError(
        "Nessuna API key trovata! Imposta almeno una tra GEMINI_API_KEY, "
        "GROQ_API_KEY o OPENROUTER_API_KEY in chiavi.txt o nell'ambiente."
    )

CARTELLA_PDF = os.path.join(CARTELLA_BASE, "giornali_oggi")
PERCORSO_PDF = os.path.join(CARTELLA_PDF, "sole_oggi.pdf")
FILE_DATA = os.path.join(CARTELLA_PDF, "ultima_edizione.txt")
FILE_TESTATA = os.path.join(CARTELLA_PDF, "testata_oggi.txt")

CARTELLA_WEB = os.path.join(CARTELLA_BASE, "ed-pomeriggio-7b3c9e1a")
CARTELLA_IMG = os.path.join(CARTELLA_WEB, "img")
CARTELLA_PAGINE = os.path.join(CARTELLA_WEB, "pagine")
NOME_COPERTINA = "copertina.jpg"
MAX_PAGINE = None  # None = elabora tutte le pagine del PDF

os.makedirs(CARTELLA_WEB, exist_ok=True)
os.makedirs(CARTELLA_IMG, exist_ok=True)
os.makedirs(CARTELLA_PAGINE, exist_ok=True)


def leggi_testata_giornale():
    if os.path.exists(FILE_TESTATA):
        with open(FILE_TESTATA, "r", encoding="utf-8") as f:
            parti = [p.strip() for p in f.read().strip().split("|", 1)]
        if len(parti) == 2 and parti[0] and parti[1]:
            return parti[0], parti[1]
    return "Il Sole 24 Ore", "Il_Sole_24_Ore.pdf"


def pdf_aggiornato_oggi():
    oggi = datetime.now().strftime("%Y-%m-%d")
    if not os.path.exists(PERCORSO_PDF) or os.path.getsize(PERCORSO_PDF) < 500_000:
        return False
    if not os.path.exists(FILE_DATA):
        return False
    with open(FILE_DATA, "r", encoding="utf-8") as f:
        return f.read().strip() == oggi


def svuota_cartella_file(percorso_cartella):
    if not os.path.exists(percorso_cartella):
        return
    for nome in os.listdir(percorso_cartella):
        percorso = os.path.join(percorso_cartella, nome)
        if os.path.isfile(percorso):
            try:
                os.remove(percorso)
            except OSError as e:
                print(f"   Avviso: impossibile rimuovere {percorso}: {e}")


def pulisci_e_parse_json(testo):
    pulito = (testo or "").strip()
    if pulito.startswith("```"):
        pulito = re.sub(r"^```(?:json)?\s*", "", pulito)
        pulito = re.sub(r"\s*```$", "", pulito)
    return json.loads(pulito)


def trova_modelli_gemini_piu_recenti(client_ai):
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
    print(f"   Modelli Gemini rilevati: {scelti}")
    return scelti


def renderizza_pagina_jpeg(pagina, zoom=1.6):
    pix = pagina.get_pixmap(matrix=fitz.Matrix(zoom, zoom), alpha=False)
    img = Image.open(io.BytesIO(pix.tobytes("png"))).convert("RGB")
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=85)
    return img, buf.getvalue()


def ritaglia_con_coordinate(img_pil, box_2d, percorso_salvataggio, margine_pct=0.015):
    try:
        if not isinstance(box_2d, list) or len(box_2d) != 4:
            return False
        ymin, xmin, ymax, xmax = box_2d
        w, h = img_pil.size
        x1 = max(0, int((xmin / 1000.0) * w) - int(w * margine_pct))
        y1 = max(0, int((ymin / 1000.0) * h) - int(h * margine_pct))
        x2 = min(w, int((xmax / 1000.0) * w) + int(w * margine_pct))
        y2 = min(h, int((ymax / 1000.0) * h) + int(h * margine_pct))
        if (x2 - x1) < 120 or (y2 - y1) < 90:
            return False
        ritaglio = img_pil.crop((x1, y1, x2, y2))
        ritaglio.save(percorso_salvataggio, format="JPEG", quality=88)
        return True
    except Exception as e:
        print(f"   Errore durante il ritaglio: {e}")
        return False


def estrai_pagine_pdf(percorso_pdf, max_pagine=MAX_PAGINE):
    print(f"1. Apro {percorso_pdf}: estraggo copertina, anteprime pagina e testo...")
    svuota_cartella_file(CARTELLA_IMG)
    svuota_cartella_file(CARTELLA_PAGINE)

    doc = fitz.open(percorso_pdf)
    pagine = []
    try:
        doc[0].get_pixmap(matrix=fitz.Matrix(1.6, 1.6)).save(
            os.path.join(CARTELLA_WEB, NOME_COPERTINA)
        )
        for i, pagina in enumerate(doc):
            if max_pagine is not None and i >= max_pagine:
                break
            num = i + 1
            nome_pag_img = f"pag_{num}.jpg"
            percorso_pag_img = os.path.join(CARTELLA_PAGINE, nome_pag_img)
            pagina.get_pixmap(matrix=fitz.Matrix(1.4, 1.4)).save(percorso_pag_img)

            img_pil, jpeg_bytes = renderizza_pagina_jpeg(pagina, zoom=1.6)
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

    print(f"   Estratte {len(pagine)} pagine pronte per l'analisi AI.")
    return pagine


def chiama_fallback_openai_compat(url, api_key, modello, prompt, jpeg_bytes, nome_provider):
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
    resp = requests.post(url, headers=headers, json=payload, timeout=90)
    resp.raise_for_status()
    contenuto = resp.json()["choices"][0]["message"]["content"]
    print(f"   -> Risposta ottenuta tramite {nome_provider} ({modello})")
    return pulisci_e_parse_json(contenuto)


def rielabora_pagina_con_ai(client_ai, modelli, nome_testata, num_pagina, testo_pagina, jpeg_bytes):
    prompt = f"""
Sei il redattore capo di un'edizione digitale mobile e desktop di {nome_testata}.
Analizza l'IMMAGINE della PAGINA {num_pagina} e il testo di supporto.

Regole:
1. Se la pagina è SOLO pubblicità, indice o vuota, restituisci "salta_pagina": true e "articoli": [].
2. Non inventare nulla e non omettere cifre, percentuali, nomi, aziende o date chiave.
3. Per ogni articolo fornisci:
   - "sintesi": 3-4 frasi chiare e complete.
   - "dati_chiave": lista di 0-4 oggetti reali con {{"valore": "...", "label": "...", "spiegazione": "..."}}. Se non ci sono dati numerici reali, lascia [].
   - "approfondimento": un paragrafo di contesto o conseguenze.
   - "immagine_box": coordinate [ymin, xmin, ymax, xmax] (0-1000) di una foto o grafico rilevante (NO loghi/icone/pubblicità), oppure null.
   - "immagine_didascalia": didascalia sintetica.

Restituisci ESCLUSIVAMENTE JSON valido con questa struttura:
{{
  "pagina": {num_pagina},
  "salta_pagina": false,
  "sezione": "Nome sezione",
  "articoli": [
    {{
      "occhiello": "Etichetta",
      "titolo": "Titolo",
      "sottotitolo": "Catenaccio",
      "tempo_lettura": "1 min",
      "sintesi": "...",
      "dati_chiave": [{{"valore": "+2,4%", "label": "Crescita", "spiegazione": "..."}}],
      "approfondimento": "...",
      "immagine_box": null,
      "immagine_didascalia": ""
    }}
  ]
}}

Testo di supporto di Pagina {num_pagina}:
{testo_pagina}
"""
    if client_ai and modelli:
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
                    if "404" in msg or "NOT_FOUND" in msg or "429" in msg or "RESOURCE_EXHAUSTED" in msg:
                        break
                    attesa = 5 * (tentativo + 1)
                    print(f"   [Pag {num_pagina}] Errore {modello} (t.{tentativo+1}): {e}. Riprovo tra {attesa}s...")
                    time.sleep(attesa)

    if GROQ_API_KEY:
        try:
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
    return html.escape(json.dumps(str(testo or ""), ensure_ascii=False), quote=True)


def genera_feed_html(pagine_elaborate, nome_testata, nome_pdf_download):
    print("3. Costruisco la web app...")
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
    nav_html += '<button class="chip chip-saved" id="btnFiltroSalvati" onclick="toggleFiltroSalvati()">Salvati (<span id="countSalvati">0</span>)</button>'
    feed_html = ""

    for p in pagine_elaborate:
        if p.get("salta_pagina"):
            continue
        num = p.get("pagina", "?")
        sezione = p.get("sezione", f"Pagina {num}")
        articoli = p.get("articoli", [])
        anteprima_pag = p.get("anteprima_pagina", "")
        if not articoli:
            continue

        nav_html += f'<a href="#pag-{num}" class="chip">P.{num}</a>'
        cards_html = ""

        for idx, art in enumerate(articoli):
            art_id = f"p{num}-a{idx}"
            evidenza_cls = "card-apertura" if idx == 0 else ""
            img_rel = art.get("immagine_rel", "")
            didascalia = art.get("immagine_didascalia", "")

            img_html = ""
            if img_rel:
                img_html = (
                    f'<figure class="art-img-wrap" onclick="apriModal({esc_js(img_rel)})">'
                    f'<img src="{esc(img_rel)}" alt="{esc(didascalia or art.get("titolo", ""))}" loading="lazy">'
                    f'{f"<figcaption>{esc(didascalia)}</figcaption>" if didascalia else ""}'
                    f"</figure>"
                )

            dati = art.get("dati_chiave", [])
            slider_extra = ""
            if dati:
                dati_cards = "".join(
                    f'<div class="dato-box"><strong>{esc(d.get("valore", ""))}</strong>'
                    f'<span>{esc(d.get("label", ""))}</span>'
                    f'<p class="dato-spieg">{esc(d.get("spiegazione", ""))}</p></div>'
                    if isinstance(d, dict)
                    else f'<div class="dato-box"><span>{esc(d)}</span></div>'
                    for d in dati
                )
                slider_extra = (
                    '<div class="slide">'
                    '<span class="slide-label">2 / 3 · Numeri e dati</span>'
                    f'<div class="dati-grid">{dati_cards}</div>'
                    "</div>"
                )

            cards_html += f"""
            <article class="articolo {evidenza_cls}" data-id="{art_id}">
                <div class="art-meta">
                    <span class="meta-pag">PAG. {num}</span>
                    <span class="meta-sez">{esc(sezione)}</span>
                    {f'<span class="meta-tag">{esc(art.get("occhiello", ""))}</span>' if art.get("occhiello") else ''}
                    <span class="meta-time">{esc(art.get("tempo_lettura", "1 min"))}</span>
                    <button class="btn-save" onclick="toggleSalva('{art_id}', this)" title="Salva articolo">★</button>
                </div>
                <h2 class="art-titolo">{esc(art.get("titolo", ""))}</h2>
                {f'<p class="art-sottotitolo">{esc(art.get("sottotitolo", ""))}</p>' if art.get("sottotitolo") else ''}
                {img_html}
                <div class="slider-wrapper">
                    <div class="slider" onscroll="aggiornaDots(this)">
                        <div class="slide">
                            <span class="slide-label">Sintesi</span>
                            <p class="slide-testo">{esc(art.get("sintesi", ""))}</p>
                        </div>
                        {slider_extra}
                        <div class="slide">
                            <span class="slide-label">Approfondimento</span>
                            <p class="slide-testo">{esc(art.get("approfondimento", ""))}</p>
                        </div>
                    </div>
                    <div class="dots">
                        <span class="dot active"></span>
                        <span class="dot"></span>
                        <span class="swipe-hint">Scorri →</span>
                    </div>
                </div>
            </article>
            """

        btn_vedi_pag = (
            f'<button class="btn-vedi-pag" onclick="apriModal({esc_js(anteprima_pag)})">Vedi pagina {num}</button>'
            if anteprima_pag else ""
        )

        feed_html += f"""
        <section id="pag-{num}" class="pagina-blocco">
            <div class="testata-pagina">
                <div><span>Pagina {num}</span><strong>{esc(sezione)}</strong></div>
                {btn_vedi_pag}
            </div>
            <div class="articoli-grid">{cards_html}</div>
        </section>
        """

    html_doc = f"""<!DOCTYPE html>
<html lang="it" data-theme="light" data-view="mobile">
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0, maximum-scale=5.0">
    <title>{esc(nome_testata)} · Edizione Digitale ({data_oggi})</title>
    <style>
        :root[data-theme="light"] {{
            --bg: #f6e7dc; --surface: #fbf2ea; --surface-alt: #f0dfd1;
            --text: #1c1917; --muted: #57534e; --accent: #b45309;
            --accent-bg: rgba(180, 83, 9, 0.1); --border: #d6c3b3; --rule: #1c1917;
        }}
        :root[data-theme="dark"] {{
            --bg: #0f1115; --surface: #171a21; --surface-alt: #1f242e;
            --text: #f3f4f6; --muted: #9ca3af; --accent: #f59e0b;
            --accent-bg: rgba(245, 158, 11, 0.14); --border: #2a303c; --rule: #f59e0b;
        }}
        :root {{ --font-scale: 1; }}
        * {{ box-sizing: border-box; margin: 0; padding: 0; }}
        html, body {{
            width: 100%; max-width: 100%; overflow-x: hidden;
            background: var(--bg); color: var(--text);
            font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
            font-size: 16px; line-height: 1.55; padding-bottom: 60px;
        }}
        .progress-bar {{ position: fixed; top: 0; left: 0; height: 3px; background: var(--accent); width: 0%; z-index: 200; }}
        .topbar {{ position: sticky; top: 0; z-index: 100; width: 100%; background: var(--bg); border-bottom: 2px solid var(--rule); padding: 10px 12px 8px; }}
        .topbar-inner, .container {{ width: 100%; max-width: 660px; margin: 0 auto; }}
        :root[data-view="desktop"] .topbar-inner, :root[data-view="desktop"] .container {{ max-width: 1200px; }}
        .topbar-row {{ display: flex; align-items: center; justify-content: space-between; gap: 8px; flex-wrap: wrap; }}
        .testata {{ flex: 1 1 auto; min-width: 0; }}
        .testata h1 {{ font-family: Georgia, serif; font-size: 1.25rem; line-height: 1.1; }}
        .testata span {{ font-size: 0.7rem; color: var(--muted); text-transform: uppercase; }}
        .view-switch {{ display: inline-flex; background: var(--surface); border: 1px solid var(--border); border-radius: 999px; padding: 2px; }}
        .view-switch button {{ border: none; background: transparent; color: var(--muted); font-size: 0.78rem; padding: 4px 10px; border-radius: 999px; cursor: pointer; }}
        .view-switch button.active {{ background: var(--accent); color: #fff; }}
        .actions {{ display: flex; align-items: center; gap: 5px; flex-wrap: wrap; }}
        .btn-icon {{ background: var(--surface); color: var(--text); border: 1px solid var(--border); border-radius: 999px; padding: 5px 9px; font-size: 0.78rem; font-weight: 600; cursor: pointer; }}
        .btn-pdf {{ background: var(--accent); color: #fff; text-decoration: none; font-weight: 700; font-size: 0.75rem; padding: 6px 12px; border-radius: 999px; }}
        .nav-pagine {{ display: flex; gap: 6px; overflow-x: auto; scrollbar-width: none; margin-top: 8px; }}
        .chip {{ flex: 0 0 auto; font-size: 0.73rem; font-weight: 600; text-decoration: none; color: var(--text); background: var(--surface); border: 1px solid var(--border); padding: 4px 10px; border-radius: 999px; cursor: pointer; }}
        .container {{ padding: 14px 12px; }}
        .hero-grid {{ display: grid; grid-template-columns: 1fr; gap: 14px; margin-bottom: 22px; }}
        :root[data-view="desktop"] .hero-grid {{ grid-template-columns: 320px 1fr; }}
        .copertina-box, .top5-box {{ background: var(--surface); border: 1px solid var(--border); border-radius: 10px; padding: 12px; }}
        .copertina-box {{ display: flex; align-items: center; gap: 14px; cursor: pointer; }}
        .copertina-box img {{ width: 86px; border-radius: 4px; }}
        .top5-box {{ border-left: 4px solid var(--accent); }}
        .top5-box ul {{ list-style: none; }}
        .top5-box li {{ padding: 5px 0; border-bottom: 1px solid var(--border); font-size: 0.84rem; }}
        .top5-box a {{ color: var(--text); text-decoration: none; }}
        .t5-pag {{ color: var(--accent); font-weight: 700; margin-right: 4px; }}
        .testata-pagina {{ display: flex; align-items: center; justify-content: space-between; border-top: 2px solid var(--rule); border-bottom: 1px solid var(--border); padding: 6px 2px; margin: 24px 0 14px; }}
        .btn-vedi-pag {{ background: var(--surface); border: 1px solid var(--border); color: var(--text); font-size: 0.73rem; padding: 4px 10px; border-radius: 999px; cursor: pointer; }}
        .articoli-grid {{ display: grid; grid-template-columns: 1fr; gap: 16px; }}
        :root[data-view="desktop"] .articoli-grid {{ grid-template-columns: repeat(2, 1fr); align-items: start; }}
        :root[data-view="desktop"] .card-apertura {{ grid-column: span 2; }}
        .articolo {{ background: var(--surface); border: 1px solid var(--border); border-radius: 8px; padding: 14px; }}
        .art-meta {{ display: flex; align-items: center; gap: 7px; font-size: 0.69rem; color: var(--muted); margin-bottom: 6px; flex-wrap: wrap; }}
        .meta-pag {{ background: var(--accent-bg); color: var(--accent); font-weight: 700; padding: 2px 6px; border-radius: 4px; }}
        .meta-time {{ margin-left: auto; }}
        .btn-save {{ background: none; border: none; font-size: 1rem; cursor: pointer; opacity: 0.4; }}
        .btn-save.saved {{ opacity: 1; color: var(--accent); }}
        .art-titolo {{ font-family: Georgia, serif; font-size: calc(1.45rem * var(--font-scale)); line-height: 1.25; margin-bottom: 8px; }}
        .art-sottotitolo {{ font-size: calc(1.0rem * var(--font-scale)); color: var(--muted); margin-bottom: 10px; }}
        .art-img-wrap {{ margin: 8px 0 10px; border-radius: 6px; overflow: hidden; border: 1px solid var(--border); background: var(--surface-alt); cursor: zoom-in; }}
        .art-img-wrap img {{ width: 100%; max-height: 320px; object-fit: contain; display: block; }}
        .art-img-wrap figcaption {{ font-size: 0.78rem; color: var(--muted); padding: 6px 10px; }}
        .slider {{ display: flex; overflow-x: auto; scroll-snap-type: x mandatory; gap: 12px; scrollbar-width: none; }}
        .slide {{ flex: 0 0 100%; scroll-snap-align: start; background: var(--surface-alt); border-radius: 6px; padding: 12px; }}
        .slide-label {{ display: block; font-size: 0.69rem; font-weight: 700; text-transform: uppercase; color: var(--accent); margin-bottom: 6px; }}
        .slide-testo {{ font-size: calc(1.05rem * var(--font-scale)); line-height: 1.6; }}
        .dati-grid {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(140px, 1fr)); gap: 8px; }}
        .dato-box {{ background: var(--surface); border: 1px solid var(--border); border-radius: 6px; padding: 8px 10px; }}
        .dato-box strong {{ font-family: Georgia, serif; font-size: 1.1rem; color: var(--accent); display: block; }}
        .dato-spieg {{ font-size: calc(0.9rem * var(--font-scale)); color: var(--muted); margin-top: 4px; }}
        .dots {{ display: flex; align-items: center; gap: 6px; margin-top: 9px; }}
        .dot {{ width: 7px; height: 7px; border-radius: 50%; background: var(--border); }}
        .dot.active {{ width: 18px; border-radius: 4px; background: var(--accent); }}
        .swipe-hint {{ margin-left: auto; font-size: 0.72rem; color: var(--muted); }}
        .modal {{ display: none; position: fixed; inset: 0; z-index: 999; background: rgba(0, 0, 0, 0.92); align-items: center; justify-content: center; padding: 16px; }}
        .modal.open {{ display: flex; }}
        .modal img {{ max-width: 100%; max-height: 92vh; border-radius: 6px; }}
        .modal-close {{ position: fixed; top: 14px; right: 18px; font-size: 1.9rem; color: #fff; cursor: pointer; background: none; border: none; }}
        @media (max-width: 640px) {{
            .testata {{ width: 100%; margin-bottom: 4px; }}
            .view-switch {{ order: 2; }}
            .actions {{ order: 3; }}
            :root[data-view="desktop"] .articoli-grid, :root[data-view="desktop"] .hero-grid {{ grid-template-columns: 1fr; }}
            :root[data-view="desktop"] .card-apertura {{ grid-column: span 1; }}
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
                <div class="view-switch">
                    <button id="btnMobile" class="active" onclick="impostaVista('mobile')">Mobile</button>
                    <button id="btnDesktop" onclick="impostaVista('desktop')">PC</button>
                </div>
                <div class="actions">
                    <button class="btn-icon" onclick="cambiaFont(-0.08)">A-</button>
                    <button class="btn-icon" onclick="cambiaFont(0.08)">A+</button>
                    <button class="btn-icon" id="themeBtn" onclick="toggleTheme()">Tema</button>
                    <a href="{esc(nome_pdf_download)}" download class="btn-pdf">PDF</a>
                </div>
            </div>
            <nav class="nav-pagine">{nav_html}</nav>
        </div>
    </header>
    <main class="container">
        <div class="hero-grid">
            <section id="copertina" class="copertina-box" onclick="apriModal({esc_js(NOME_COPERTINA)})">
                <img src="{NOME_COPERTINA}" alt="Copertina">
                <div><h3>Prima Pagina originale</h3><p>Tocca per ingrandire.</p></div>
            </section>
            <section class="top5-box"><h3>In 5 punti</h3><ul>{top_5_html}</ul></section>
        </div>
        {feed_html}
    </main>
    <div id="modalViewer" class="modal" onclick="chiudiModal()">
        <button class="modal-close" onclick="chiudiModal()">×</button>
        <img id="modalImg" src="" alt="Anteprima">
    </div>
    <script>
        function aggiornaDots(slider) {{
            const idx = Math.round(slider.scrollLeft / (slider.clientWidth || 1));
            const dots = slider.parentElement.querySelectorAll('.dot');
            dots.forEach((d, i) => d.classList.toggle('active', i === idx));
        }}
        function apriModal(src) {{ document.getElementById('modalImg').src = src; document.getElementById('modalViewer').classList.add('open'); }}
        function chiudiModal() {{ document.getElementById('modalViewer').classList.remove('open'); }}
        function applicaTema(tema) {{ document.documentElement.setAttribute('data-theme', tema); localStorage.setItem('sole_tema', tema); }}
        function toggleTheme() {{ applicaTema((document.documentElement.getAttribute('data-theme') || 'light') === 'light' ? 'dark' : 'light'); }}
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
                const isSaved = salvati.includes(id);
                const btn = card.querySelector('.btn-save');
                if (btn) btn.classList.toggle('saved', isSaved);
                card.style.display = (filtroSalvati && !isSaved) ? 'none' : '';
            }});
            document.querySelectorAll('.pagina-blocco').forEach(sec => {{
                const visibili = sec.querySelectorAll('.articolo:not([style*="display: none"])').length;
                sec.style.display = (!filtroSalvati || visibili > 0) ? '' : 'none';
            }});
        }}
        function toggleSalva(id) {{
            salvati = salvati.includes(id) ? salvati.filter(x => x !== id) : salvati.concat(id);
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
            document.getElementById('progressBar').style.width = ((h.scrollTop / (h.scrollHeight - h.clientHeight || 1)) * 100) + '%';
        }});
        applicaTema(localStorage.getItem('sole_tema') || 'light');
        const vistaSalvata = localStorage.getItem('sole_vista');
        impostaVista(window.innerWidth <= 768 ? 'mobile' : (vistaSalvata || 'mobile'));
        document.documentElement.style.setProperty('--font-scale', fontScale.toFixed(2));
        aggiornaStatoSalvati();
    </script>
</body>
</html>
"""
    percorso_html = os.path.join(CARTELLA_WEB, "index.html")
    with open(percorso_html, "w", encoding="utf-8") as f:
        f.write(html_doc)
    print(f"FATTO! Generato {percorso_html}")


def main():
    if not pdf_aggiornato_oggi():
        from scarica_pdf import esegui_download
        esegui_download()

    if not os.path.exists(PERCORSO_PDF):
        raise FileNotFoundError(f"PDF non trovato in {PERCORSO_PDF}")

    nome_testata, nome_pdf_download = leggi_testata_giornale()
    pagine = estrai_pagine_pdf(PERCORSO_PDF)

    client_ai = genai.Client(api_key=GEMINI_API_KEY) if GEMINI_API_KEY else None
    modelli = trova_modelli_gemini_piu_recenti(client_ai) if client_ai else []

    pagine_elaborate = []
    for p in pagine:
        num = p["numero"]
        print(f"2. Elaboro pagina {num}...")
        dati = rielabora_pagina_con_ai(
            client_ai, modelli, nome_testata, num, p["testo"], p["jpeg_bytes"]
        )
        dati["anteprima_pagina"] = p["anteprima_pagina"]
        for idx, art in enumerate(dati.get("articoli", [])):
            box = art.get("immagine_box")
            if box:
                nome_img = f"pag_{num}_art_{idx + 1}.jpg"
                percorso_img = os.path.join(CARTELLA_IMG, nome_img)
                if ritaglia_con_coordinate(p["img_pil"], box, percorso_img):
                    art["immagine_rel"] = f"img/{nome_img}"
        pagine_elaborate.append(dati)

    genera_feed_html(pagine_elaborate, nome_testata, nome_pdf_download)


if __name__ == "__main__":
    main()
