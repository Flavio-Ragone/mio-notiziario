import os
import shutil
import asyncio
from datetime import datetime
from urllib.parse import urlparse, parse_qs
from telethon import TelegramClient
from telethon.sessions import StringSession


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

API_ID = int(os.environ['TG_API_ID'])
API_HASH = os.environ['TG_API_HASH']
STRING_SESSION = os.environ['TG_STRING_SESSION']

client = TelegramClient(StringSession(STRING_SESSION), API_ID, API_HASH)

CANALE_ORIGINE = 'Edicola Download'
TESTO_BOTTONE_GIORNALE = 'Il Sole 24ore'

CARTELLA_BASE = os.path.dirname(os.path.abspath(__file__))
CARTELLA_PDF = os.path.join(CARTELLA_BASE, 'giornali_oggi')
CARTELLA_WEB = os.path.join(CARTELLA_BASE, 'ed-pomeriggio-7b3c9e1a')
NOME_PDF_FISSO = 'sole_oggi.pdf'
NOME_PDF_DOWNLOAD = 'Il_Sole_24_Ore.pdf'
FILE_DATA = os.path.join(CARTELLA_PDF, 'ultima_edizione.txt')

os.makedirs(CARTELLA_PDF, exist_ok=True)
os.makedirs(CARTELLA_WEB, exist_ok=True)


async def scarica_sole():
    percorso_fisso = os.path.join(CARTELLA_PDF, NOME_PDF_FISSO)
    percorso_web = os.path.join(CARTELLA_WEB, NOME_PDF_DOWNLOAD)
    oggi = datetime.now().strftime("%Y-%m-%d")

    # Evita di riscaricare il PDF se hai già scaricato l'edizione di oggi
    if os.path.exists(percorso_fisso) and os.path.exists(FILE_DATA):
        with open(FILE_DATA, 'r', encoding='utf-8') as f:
            if f.read().strip() == oggi:
                shutil.copy2(percorso_fisso, percorso_web)
                print(f"PDF di oggi ({oggi}) già presente in locale. Salto il download!")
                return

    print(f"1. Cerco il canale '{CANALE_ORIGINE}'...")
    canale_trovato = None
    async for dialog in client.iter_dialogs():
        if CANALE_ORIGINE.lower() in (dialog.name or '').lower():
            canale_trovato = dialog.entity
            print(f"   Trovato: '{dialog.name}' (ID: {dialog.id})")
            break

    if not canale_trovato:
        raise RuntimeError(f"Canale '{CANALE_ORIGINE}' non trovato.")

    print(f"2. Cerco il bottone '{TESTO_BOTTONE_GIORNALE}' negli ultimi 15 post...")
    link_bot = None
    async for msg in client.iter_messages(canale_trovato, limit=15):
        if msg.buttons:
            for riga in msg.buttons:
                for bottone in riga:
                    if TESTO_BOTTONE_GIORNALE.lower() in (bottone.text or '').lower() and bottone.url:
                        link_bot = bottone.url
                        break
                if link_bot:
                    break
        if link_bot:
            break

    if not link_bot:
        raise RuntimeError(f"Bottone '{TESTO_BOTTONE_GIORNALE}' non trovato.")

    parsed = urlparse(link_bot)
    bot_username = parsed.path.strip('/')
    start_param = parse_qs(parsed.query).get('start', [''])[0]
    comando = f"/start {start_param}".strip()
    print(f"3. Invio '{comando}' a @{bot_username}...")

    async with client.conversation(bot_username, timeout=120) as conv:
        risposta = None
        for tentativo in range(2):
            try:
                await conv.send_message(comando)
                risposta = await conv.get_response()
                break
            except (asyncio.TimeoutError, TimeoutError):
                print(f"   Timeout del bot sulla prima risposta (tentativo {tentativo + 1}/2), riprovo...")

        if not risposta:
            raise TimeoutError(f"@{bot_username} non ha risposto dopo 2 tentativi.")

        trovato_download = False
        if risposta.buttons:
            for riga in risposta.buttons:
                for bottone in riga:
                    if 'DOWNLOAD' in (bottone.text or '').upper():
                        print(f"4. Clicco su '{bottone.text}'...")
                        await bottone.click()
                        trovato_download = True
                        break
                if trovato_download:
                    break

        if not trovato_download:
            raise RuntimeError("Bottone 'DOWNLOAD FILE' non trovato nella risposta del bot.")

        print("5. In attesa del PDF dal bot...")
        msg_file = None
        for tentativo in range(2):
            try:
                msg_file = await conv.get_response()
                break
            except (asyncio.TimeoutError, TimeoutError):
                print(f"   Timeout in attesa del PDF (tentativo {tentativo + 1}/2), continuo ad aspettare...")

        if not msg_file:
            raise TimeoutError(f"@{bot_username} non ha inviato il PDF entro il tempo massimo.")

        if not msg_file.file:
            raise RuntimeError(f"Il bot non ha inviato un file. Risposta: {msg_file.text}")

        print(f"6. Scarico {msg_file.file.name or 'PDF'}...")
        await msg_file.download_media(file=percorso_fisso)

        shutil.copy2(percorso_fisso, percorso_web)
        with open(FILE_DATA, 'w', encoding='utf-8') as f:
            f.write(oggi)

        print(f"FATTO! Salvato in {percorso_fisso} e pronto per il sito in {percorso_web}.")


def esegui_download():
    with client:
        client.loop.run_until_complete(scarica_sole())


if __name__ == "__main__":
    esegui_download()