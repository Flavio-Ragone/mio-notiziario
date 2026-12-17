import os
import re
import asyncio
from urllib.parse import urlparse, parse_qs
import fitz  # libreria pymupdf
from google import genai
from telethon import TelegramClient
from telethon.sessions import StringSession

API_ID = int(os.environ['TG_API_ID'])
API_HASH = os.environ['TG_API_HASH']
STRING_SESSION = os.environ['TG_STRING_SESSION']
GEMINI_API_KEY = os.environ['GEMINI_API_KEY']

client = TelegramClient(StringSession(STRING_SESSION), API_ID, API_HASH)

CANALE_ORIGINE = 'Edicola Download'
TESTO_BOTTONE_GIORNALE = 'Il Sole 24ore'
CARTELLA_DESTINAZIONE = './giornali_oggi'

os.makedirs(CARTELLA_DESTINAZIONE, exist_ok=True)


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

            # 8. Estrazione del testo dal PDF
            print("8. Estraggo il testo dal PDF...")
            doc = fitz.open(percorso)
            testo_giornale = ""
            for pagina in doc:
                testo_giornale += pagina.get_text("text") + "\n"
            doc.close()

            testo_ridotto = testo_giornale[:250000]
            print(f"   Estratti circa {len(testo_ridotto)} caratteri.")

            # 9. Riassunto personalizzato con Gemini
            print("9. Genero il riassunto personalizzato con Gemini...")
            client_ai = genai.Client(api_key=GEMINI_API_KEY)

            prompt = (
                "Sei un analista e redattore di una rassegna stampa mattutina per lettura rapida su smartphone.\n"
                "Analizza il testo di questo quotidiano ed estrai un briefing strutturato esattamente con questi criteri:\n\n"
                "1. **Economia e Mercati** (PRIORITÀ ALTA): dati macroeconomici, borse, tassi, aziende rilevanti, decisioni finanziarie.\n"
                "2. **Politica Italiana ed Estera** (PRIORITÀ ALTA): riforme, manovre, elezioni, geopolitica e crisi internazionali rilevanti.\n"
                "3. **Notizie Locali / Principali** (BASSA PRIORITÀ): riporta SOLO 3-5 titoli essenziali in una riga ciascuno.\n"
                "   - **ESCLUDI** quasi totalmente cronaca nera, incidenti, pettegolezzi e dettagli locali minori.\n\n"
                "Formatta il testo in modo pulito e scorrevole per telefono (frasi brevi, punti elenco, grassetti sui concetti chiave).\n\n"
                f"Testo del giornale:\n{testo_ridotto}"
            )

            risposta_ai = client_ai.models.generate_content(
                model="gemini-3.5-flash-lite",
                contents=prompt,
            )

            testo_riassunto = risposta_ai.text or "Nessun riassunto generato."
            file_riassunto = os.path.join(CARTELLA_DESTINAZIONE, "riassunto_oggi.md")
            with open(file_riassunto, "w", encoding="utf-8") as f:
                f.write(testo_riassunto)

            print(f"\nRIASSUNTO SALVATO IN: {file_riassunto}")

            # 10. Invio nei tuoi Messaggi Salvati su Telegram (spezzato se lungo)
            print("10. Invio il riassunto nei tuoi Messaggi Salvati su Telegram...")
            for i in range(0, len(testo_riassunto), 4000):
                await client.send_message('me', testo_riassunto[i:i+4000])
            print("FATTO! Riassunto inviato su Telegram.")

    except Exception as e:
        print(f"ERRORE durante l'esecuzione: {e}")


with client:
    client.loop.run_until_complete(estrai_e_scarica())