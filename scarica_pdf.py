import asyncio
import os
import shutil
from datetime import datetime
from urllib.parse import parse_qs, urlparse

from telethon import TelegramClient
from telethon.sessions import StringSession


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

API_ID = int(os.environ["TG_API_ID"])
API_HASH = os.environ["TG_API_HASH"]
STRING_SESSION = os.environ["TG_STRING_SESSION"]

client = TelegramClient(StringSession(STRING_SESSION), API_ID, API_HASH)

CANALE_ORIGINE = "Edicola Download"

GIORNALI_PRIORITA = [
    (["sole 24ore", "sole 24 ore", "il sole"], "Il Sole 24 Ore", "Il_Sole_24_Ore.pdf"),
    (["corriere della sera", "corriere"], "Corriere della Sera", "Corriere_della_Sera.pdf"),
    (["la repubblica", "repubblica"], "la Repubblica", "La_Repubblica.pdf"),
]

CARTELLA_BASE = os.path.dirname(os.path.abspath(__file__))
CARTELLA_PDF = os.path.join(CARTELLA_BASE, "giornali_oggi")
CARTELLA_WEB = os.path.join(CARTELLA_BASE, "ed-pomeriggio-7b3c9e1a")
NOME_PDF_FISSO = "sole_oggi.pdf"
FILE_DATA = os.path.join(CARTELLA_PDF, "ultima_edizione.txt")
FILE_TESTATA = os.path.join(CARTELLA_PDF, "testata_oggi.txt")

os.makedirs(CARTELLA_PDF, exist_ok=True)
os.makedirs(CARTELLA_WEB, exist_ok=True)


def _leggi_testata_valida():
    if not os.path.exists(FILE_TESTATA):
        return None
    with open(FILE_TESTATA, "r", encoding="utf-8") as f:
        parti = [p.strip() for p in f.read().strip().split("|", 1)]
    if len(parti) == 2 and parti[0] and parti[1]:
        return parti[0], parti[1]
    return None


async def prova_scarica_giornale(canale_trovato, parole_chiave, nome_testata, nome_file_web):
    print(f"\n--- Provo a cercare '{nome_testata}' negli ultimi 15 post ---")
    link_bot = None
    async for msg in client.iter_messages(canale_trovato, limit=15):
        if msg.buttons:
            for riga in msg.buttons:
                for bottone in riga:
                    testo_btn = (bottone.text or "").lower()
                    if any(pk in testo_btn for pk in parole_chiave) and bottone.url:
                        link_bot = bottone.url
                        print(f"   Trovato bottone: '{bottone.text}'")
                        break
                if link_bot:
                    break
        if link_bot:
            break

    if not link_bot:
        print(f"   Bottone per '{nome_testata}' non trovato.")
        return False

    parsed = urlparse(link_bot)
    bot_username = parsed.path.strip("/")
    start_param = parse_qs(parsed.query).get("start", [""])[0]
    comando = f"/start {start_param}".strip()
    print(f"   Invio '{comando}' a @{bot_username}...")

    async with client.conversation(bot_username, timeout=120) as conv:
        risposta = None
        for tentativo in range(2):
            try:
                await conv.send_message(comando)
                risposta = await conv.get_response()
                break
            except (asyncio.TimeoutError, TimeoutError):
                print(f"   Timeout prima risposta per '{nome_testata}' (tentativo {tentativo + 1}/2).")

        if not risposta:
            return False

        trovato_download = False
        if risposta.buttons:
            for riga in risposta.buttons:
                for bottone in riga:
                    if "DOWNLOAD" in (bottone.text or "").upper():
                        print(f"   Clicco su '{bottone.text}'...")
                        await bottone.click()
                        trovato_download = True
                        break
                if trovato_download:
                    break

        if not trovato_download:
            print(f"   Bottone 'DOWNLOAD FILE' non trovato per '{nome_testata}'.")
            return False

        print(f"   In attesa del PDF di '{nome_testata}'...")
        msg_file = None
        for tentativo in range(2):
            try:
                msg_file = await conv.get_response()
                break
            except (asyncio.TimeoutError, TimeoutError):
                print(f"   Timeout attesa PDF per '{nome_testata}' (tentativo {tentativo + 1}/2).")

        if not msg_file or not msg_file.file:
            print(f"   Il bot non ha inviato il PDF per '{nome_testata}'.")
            return False

        percorso_fisso = os.path.join(CARTELLA_PDF, NOME_PDF_FISSO)
        percorso_tmp = percorso_fisso + ".part"
        percorso_web = os.path.join(CARTELLA_WEB, nome_file_web)
        oggi = datetime.now().strftime("%Y-%m-%d")

        print(f"   Scarico {msg_file.file.name or nome_file_web}...")
        await msg_file.download_media(file=percorso_tmp)

        if not os.path.exists(percorso_tmp) or os.path.getsize(percorso_tmp) < 500_000:
            print(f"   File scaricato non valido o troppo piccolo per '{nome_testata}'.")
            if os.path.exists(percorso_tmp):
                os.remove(percorso_tmp)
            return False

        os.replace(percorso_tmp, percorso_fisso)
        shutil.copy2(percorso_fisso, percorso_web)

        with open(FILE_DATA, "w", encoding="utf-8") as f:
            f.write(oggi)
        with open(FILE_TESTATA, "w", encoding="utf-8") as f:
            f.write(f"{nome_testata}|{nome_file_web}")

        print(f"FATTO! Scaricato '{nome_testata}' in {percorso_web}.")
        return True


async def scarica_sole():
    percorso_fisso = os.path.join(CARTELLA_PDF, NOME_PDF_FISSO)
    oggi = datetime.now().strftime("%Y-%m-%d")
    testata_valida = _leggi_testata_valida()

    if (
        os.path.exists(percorso_fisso)
        and os.path.getsize(percorso_fisso) >= 500_000
        and os.path.exists(FILE_DATA)
        and testata_valida
    ):
        with open(FILE_DATA, "r", encoding="utf-8") as f:
            if f.read().strip() == oggi:
                nome_t, file_w = testata_valida
                shutil.copy2(percorso_fisso, os.path.join(CARTELLA_WEB, file_w))
                print(f"PDF di oggi ({oggi} - {nome_t}) già presente. Salto il download!")
                return

    print(f"1. Cerco il canale '{CANALE_ORIGINE}'...")
    canale_trovato = None
    async for dialog in client.iter_dialogs():
        if CANALE_ORIGINE.lower() in (dialog.name or "").lower():
            canale_trovato = dialog.entity
            print(f"   Trovato: '{dialog.name}' (ID: {dialog.id})")
            break

    if not canale_trovato:
        raise RuntimeError(f"Canale '{CANALE_ORIGINE}' non trovato.")

    for parole_chiave, nome_testata, nome_file_web in GIORNALI_PRIORITA:
        try:
            riuscito = await prova_scarica_giornale(
                canale_trovato, parole_chiave, nome_testata, nome_file_web
            )
            if riuscito:
                return
        except Exception as e:
            print(f"   Errore imprevisto su '{nome_testata}': {e}. Passo al prossimo...")

    raise RuntimeError(
        "Nessun quotidiano disponibile (falliti Il Sole 24 Ore, Corriere della Sera e la Repubblica)."
    )


def esegui_download():
    with client:
        client.loop.run_until_complete(scarica_sole())


if __name__ == "__main__":
    esegui_download()
