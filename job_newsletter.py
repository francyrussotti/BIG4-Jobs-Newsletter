# ============================================================
#  📰 JOB NEWSLETTER — Big4 & consulting
#  Paesi: Italia, Belgio, Lussemburgo, Irlanda (Paesi Bassi tolti l'8/12/2026)
#  Aziende: EY | PwC | Deloitte | KPMG | Accenture | NTT DATA | Capgemini
#           Roland Berger | Simon-Kucher | Oliver Wyman | Gartner | Grant Thornton
#           Bip e Digital360 (solo Italia)
#  Solo siti carriere ufficiali delle aziende (nessun aggregatore).
#  L'elenco completo delle fonti è in elenco_fonti().
#
#  Scheduling: GitHub Actions (vedi .github/workflows/newsletter.yml)
# ============================================================

import requests
from bs4 import BeautifulSoup
from datetime import datetime, timedelta
import smtplib
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
import json, time, re, os, hashlib, sys
import html as html_lib
from zoneinfo import ZoneInfo

try:
    from playwright.sync_api import sync_playwright, TimeoutError as PWTimeout
    PLAYWRIGHT_OK = True
    print("✅ Playwright disponibile")
except ImportError:
    PLAYWRIGHT_OK = False
    print("⚠️  Playwright non trovato — i fallback Playwright non funzioneranno")

# ============================================================
# ✏️  CONFIGURAZIONE  (valori dai Secrets GitHub)
# ============================================================

GMAIL_MITTENTE     = os.environ.get("GMAIL_MITTENTE",     "")
GMAIL_PASSWORD     = os.environ.get("GMAIL_PASSWORD",     "")
EMAIL_DESTINATARIO = os.environ.get("EMAIL_DESTINATARIO", "")
COPIA_AL_MITTENTE  = True   # il reinvio a una sola persona (reinvia.py) la spegne

# Copia filtrata per chi possiede il repo: le regole sono quelle di jobs-aggregator
# (config.yaml e aggregator/filters.py), scaricate dal workflow in questa cartella.
# Il proprietario si riconosce confrontando il nome utente GitHub con la parte
# dell'indirizzo prima della @ (senza punti), così nessun indirizzo sta nel repo pubblico.
FILTRO_DIR   = os.environ.get("FILTRO_DIR") or os.path.join(
    os.path.dirname(os.path.abspath(__file__)), "jobs-aggregator")
PROPRIETARIO = os.environ.get("GITHUB_REPOSITORY_OWNER", "")

# File locale dove vengono salvati gli ID delle offerte già inviate
SEEN_FILE = "seen_jobs.json"

# ============================================================
# 🩺  PARAMETRI DEL MONITORAGGIO
# ============================================================

# Quante run conservare nello storico dei conteggi (serve a calcolare la mediana)
STORICO_MAX_RUN = 14
# Quante run servono come minimo prima di poter dare un giudizio sul calo
STORICO_MIN_RUN = 3
# Sotto questa frazione della mediana storica, il calo è considerato sospetto
SOGLIA_CALO = 0.5
# Se la quota di "nuove" sul totale supera questo valore (con storico presente),
# è probabile che la deduplica non stia funzionando
SOGLIA_NUOVE_ANOMALE = 0.9
# Se una fonte raccoglie meno di questa frazione delle offerte che il sito
# DICHIARA, la raccolta è incompleta: le offerte mancanti riemergeranno nei
# giorni successivi come false "nuove". Va segnalato.
SOGLIA_COPERTURA = 0.95
# Sotto questa mediana storica una fonte è "piccola": 0 offerte è un avviso,
# non un errore che fa fallire la run
SOGLIA_FONTE_PICCOLA = 5

# Le offerte "nuove" per il tracker ma pubblicate da più di questi giorni NON
# vengono mostrate nell'email (restano comunque salvate come viste). Capita con
# annunci riaperti o resi visibili tardi, che mantengono la data originale.
# Si applica solo alle fonti che forniscono una data. None = filtro disattivato.
MAX_GIORNI_NUOVA = 30

# Recupero una tantum: offerte mai inviate perché lo scraper non le trovava
# (EY, ottobre 2026: sedi di Trieste, Siena, Tournai e Gosselies mancanti).
# Sono più vecchie di MAX_GIORNI_NUOVA ma vanno mostrate UNA volta; dopo
# l'invio finiscono in seen_jobs.json e non tornano. Valido fino alla data
# indicata, poi il blocco si può cancellare.
RECUPERO_UNA_TANTUM = {
    "fino_al": "2026-11-15",
    "titoli": {"EY": ["FAAS Trieste", "Healthcare e Life science - Siena",
                      "Tournai", "Gosselies"]},
}

# Fonti intere da recuperare una volta (fonte → ultimo giorno). Ottobre 2026:
# NTT DATA Irlanda scartava 10 offerte su 16 (link di candidatura sbagliato sul
# portale); Deloitte e KPMG Lussemburgo ne perdevano fino a 25 e 10 per la
# paginazione senza ordine. Le offerte ritrovate, anche se più vecchie di
# MAX_GIORNI_NUOVA, si mostrano una volta; poi il blocco si può cancellare.
RECUPERO_FONTI = {"NTT DATA Irlanda": "2026-11-07", "Deloitte Lussemburgo": "2026-11-07",
                  "KPMG Lussemburgo": "2026-11-07"}

def _da_recuperare(fonte, offerta):
    if fonte in RECUPERO_FONTI and oggi_italia() <= RECUPERO_FONTI[fonte]:
        return True
    if oggi_italia() > RECUPERO_UNA_TANTUM["fino_al"]:
        return False
    t = (offerta.get("titolo") or "").lower()
    return any(k.lower() in t for k in RECUPERO_UNA_TANTUM["titoli"].get(fonte, []))

# Etichette mostrate accanto a ogni offerta nell'email, dedotte dal titolo.
# Per ciascun gruppo vince la PRIMA regola che corrisponde (l'ordine conta);
# se nessuna corrisponde, l'etichetta del gruppo non compare.
ETICHETTE_LIVELLO = [
    ("Stage",   r"\b(stage|stagiaire|intern(ship)?|tirocini[oa])\b"),
    ("Junior",  r"\b(junior|jr\.?|graduate|neolaureat[oie]|entry[ -]level|assistant)\b"),
    ("Manager", r"\b(manager|director|partner|head of|lead)\b"),
    ("Senior",  r"\b(senior|sr\.?|experienced)\b"),
]
ETICHETTE_AREA = [
    ("Audit",      r"\b(audit|assurance|revisione)\b"),
    ("Tax & Legal", r"\b(tax|fiscal\w*|tributari\w*|legal|legale)\b"),
    ("Deals",      r"\b(deals?|m&a|valuation|transaction\w*|corporate finance)\b"),
    ("Tech",       r"\b(developer|engineer\w*|sap|cloud|data|cyber\w*|software|architect|devops|"
                   r"java|python|it)\b"),
    ("Consulting", r"\b(consult\w*|advisory|strategy|business analyst)\b"),
]

# Copertura per fonte: {fonte: (raccolte, dichiarate)}.
# La riempiono gli scraper che conoscono il totale dichiarato dal sito.
COPERTURA = {}

def registra_copertura(fonte, raccolte, dichiarate):
    if dichiarate:
        COPERTURA[fonte] = (raccolte, dichiarate)
        if raccolte < dichiarate:
            print(f"    ⚠️  {fonte}: raccolte {raccolte} su {dichiarate} dichiarate")

# ============================================================
# 👁️  FILTRO "GIÀ VISTI"
# ============================================================

def _job_id(azienda: str, offerta: dict) -> str:
    """Genera un ID stabile per un'offerta: URL > titolo+location come fallback.
    Se lo scraper fornisce "_id_src", l'ID si calcola da quello invece che
    dall'URL mostrato: così si può cambiare il link nell'email (es. pagina
    dell'offerta invece del modulo di candidatura) senza invalidare gli ID
    già salvati in seen_jobs.json."""
    url = (offerta.get("_id_src") or offerta.get("url", "")).strip()
    if url:
        raw = url
    else:
        raw = f"{azienda}|{offerta.get('titolo','').strip().lower()}|{offerta.get('location','').strip().lower()}"
    return hashlib.md5(raw.encode()).hexdigest()

def _senza_apply(url: str) -> str:
    """Gli URL Workday che finiscono con /apply aprono direttamente il modulo
    di candidatura: togliendo il suffisso si apre la pagina dell'offerta."""
    return re.sub(r"/apply/?$", "", url or "")

_MESI_ABBR = {"gen": 1, "feb": 2, "mar": 3, "apr": 4, "mag": 5, "giu": 6, "lug": 7,
              "ago": 8, "set": 9, "ott": 10, "nov": 11, "dic": 12,
              "jan": 1, "may": 5, "jun": 6, "jul": 7, "aug": 8, "sep": 9, "oct": 10, "dec": 12}

def _eta_giorni(data):
    """Età in giorni di un'offerta a partire dal campo "data" delle varie fonti:
    ISO "2026-09-30" (PwC Italia, Bip, EY), "2 ott 2026" (KPMG), "Dec 23, 2026" (Capgemini),
    "Offerta pubblicata 9 giorni fa" / "ieri" / "oggi" (Accenture).
    Ritorna None se la data manca o non è riconoscibile (→ l'offerta si mostra)."""
    t = (data or "").strip().lower()
    if not t:
        return None
    oggi = datetime.now().date()
    try:
        m = re.match(r"(\d{4})-(\d{2})-(\d{2})", t)
        if m:
            return (oggi - datetime(int(m[1]), int(m[2]), int(m[3])).date()).days
        m = re.match(r"(\d{1,2})[ /.-]([a-z]{3})[a-z]*\.?[ /.-](\d{4})", t)
        if m and m[2] in _MESI_ABBR:
            return (oggi - datetime(int(m[3]), _MESI_ABBR[m[2]], int(m[1])).date()).days
        m = re.match(r"([a-z]{3})[a-z]*\.? (\d{1,2}),? (\d{4})", t)
        if m and m[1] in _MESI_ABBR:
            return (oggi - datetime(int(m[3]), _MESI_ABBR[m[1]], int(m[2])).date()).days
        m = re.match(r"(\d{1,2})/(\d{1,2})/(\d{2,4})", t)
        if m:
            anno = int(m[3]) + (2000 if len(m[3]) == 2 else 0)
            return (oggi - datetime(anno, int(m[2]), int(m[1])).date()).days
    except ValueError:
        return None
    if "oggi" in t or "today" in t:
        return 0
    if "ieri" in t or "yesterday" in t:
        return 1
    m = re.search(r"(\d+)\+?\s*(giorni|days)", t)
    if m:
        return int(m[1]) + (1 if ("più di" in t or "+" in t) else 0)
    return None

def _workday_data(testo):
    """Workday (PwC Belgio, Accenture) dà solo date relative: "Offerta pubblicata
    24 giorni fa", "oggi", "ieri", "più di 30 giorni fa". Le date esatte si
    convertono in AAAA-MM-GG come le altre fonti; "più di 30 giorni" resta testo
    (la data reale non è nota), ma _eta_giorni lo riconosce comunque come vecchia."""
    eta = _eta_giorni(testo)
    t = (testo or "").lower()
    if eta is None or "più di" in t or "+" in t:
        return (testo or "").replace("Offerta pubblicata ", "")
    return (datetime.now() - timedelta(days=eta)).strftime("%Y-%m-%d")

# Nomi di fonte cambiati nel tempo (vecchio → nuovo), per lo storico dei conteggi
FONTI_RINOMINATE = {"NTT DATA": "NTT DATA Italia", "Accenture": "Accenture Italia",
                    "Deloitte": "Deloitte Italia", "KPMG": "KPMG Italia",
                    "Capgemini": "Capgemini Italia"}

# Prima run di una fonte appena aggiunta: tutte le sue offerte risulterebbero
# "nuove" (centinaia). Si mostrano solo quelle pubblicate negli ultimi N giorni;
# le altre (e quelle senza data) si registrano come viste senza mostrarle.
GIORNI_FONTE_NUOVA = 7

class SeenIlleggibile(Exception):
    """seen_jobs.json esiste ma non si riesce a leggere."""

def carica_seen() -> tuple[set, list]:
    """Restituisce (ID già visti, storico dei conteggi per fonte).

    Se il file ESISTE ma è illeggibile (JSON troncato, conflitto di merge,
    struttura inattesa) solleva SeenIlleggibile: proseguire con un insieme
    vuoto farebbe inviare come "nuove" tutte le ~3000 offerte monitorate e
    sovrascriverebbe lo storico. Meglio fermarsi e far fallire la run."""
    if not os.path.exists(SEEN_FILE):
        print(f"📂 {SEEN_FILE} non trovato — prima esecuzione, tutte le offerte sono nuove")
        return set(), []
    try:
        with open(SEEN_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
        if not isinstance(data, dict) or not isinstance(data.get("ids", []), list):
            raise ValueError("struttura inattesa (manca la lista 'ids')")
        ids     = {i for i in data.get("ids", []) if isinstance(i, str)}
        storico = [r for r in (data.get("storico_conteggi") or []) if isinstance(r, dict)]
        # Fonti rinominate: lo storico dei conteggi resta collegato al nuovo nome
        for run in storico:
            c = run.get("conteggi")
            if isinstance(c, dict):
                for vecchio, nuovo in FONTI_RINOMINATE.items():
                    if vecchio in c and nuovo not in c:
                        c[nuovo] = c.pop(vecchio)
    except Exception as e:
        raise SeenIlleggibile(f"{SEEN_FILE} illeggibile: {e}") from e
    print(f"📂 Caricati {len(ids)} ID già visti da {SEEN_FILE} · storico: {len(storico)} run")
    return ids, storico

def oggi_italia() -> str:
    """Data di oggi in Italia (AAAA-MM-GG): GitHub gira in UTC."""
    return datetime.now(ZoneInfo("Europe/Rome")).strftime("%Y-%m-%d")

def leggi_ultimo_invio():
    """Data (ora italiana) dell'ultima newsletter inviata con successo, o None."""
    try:
        with open(SEEN_FILE, "r", encoding="utf-8") as f:
            return json.load(f).get("ultimo_invio")
    except Exception:
        return None

def salva_seen(seen: set, storico: list, ultimo_invio=None):
    """Scrittura atomica: si scrive un file temporaneo e lo si rinomina. Se la
    run si interrompe a metà scrittura, seen_jobs.json resta quello di prima
    invece di rimanere troncato (e illeggibile alla run successiva)."""
    tmp = SEEN_FILE + ".tmp"
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump({
                "ids":               sorted(seen),   # ordinati: diff git stabili tra una run e l'altra
                "aggiornato":        datetime.now().isoformat(),
                # Serve a inviare UNA sola newsletter al giorno anche se il
                # workflow parte più volte (più orari pianificati + avvio esterno)
                "ultimo_invio":      ultimo_invio or leggi_ultimo_invio(),
                "storico_conteggi":  storico[-STORICO_MAX_RUN:],   # solo le ultime N run
            }, f, indent=2)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, SEEN_FILE)
        print(f"💾 Salvati {len(seen)} ID in {SEEN_FILE}")
    except Exception as e:
        print(f"⚠️  Errore scrittura {SEEN_FILE}: {e}")
        try:
            os.remove(tmp)
        except OSError:
            pass

def filtra_nuove(azienda: str, offerte: list, seen: set) -> tuple[list, set]:
    nuove = []
    nuovi_ids = set()
    for o in offerte:
        job_id = _job_id(azienda, o)
        # "not in nuovi_ids": la stessa offerta presente due volte nella
        # raccolta di oggi compare una sola volta nell'email
        if job_id not in seen and job_id not in nuovi_ids:
            nuove.append(o)
            nuovi_ids.add(job_id)
    seen_aggiornato = seen | nuovi_ids
    print(f"   → {len(offerte)} trovate · {len(nuove)} nuove · {len(offerte)-len(nuove)} già viste")
    return nuove, seen_aggiornato

# ============================================================
# 🩺  HEALTH CHECK — rileva scraper rotti e anomalie di deduplica
#
#  Serve perché un sito che cambia struttura NON produce un errore:
#  lo scraper restituisce semplicemente 0 (o molte meno) offerte e
#  il workflow resta verde. Qui i cali vengono resi espliciti.
# ============================================================

def _mediana(valori: list) -> float:
    if not valori:
        return 0.0
    v = sorted(valori)
    n = len(v)
    return float(v[n // 2]) if n % 2 else (v[n // 2 - 1] + v[n // 2]) / 2

def health_check(conteggi: dict, nuove_per_fonte: dict, storico: list) -> list:
    """Confronta i conteggi di oggi con lo storico. Restituisce una lista di problemi:
    ogni problema è (gravità, fonte, messaggio) con gravità 'bloccante' o 'sospetto'."""
    problemi = []

    for fonte, trovate in conteggi.items():
        # Storico dei conteggi passati per questa fonte. Gli zeri (giorni in cui
        # lo scraper era rotto, già segnalati come bloccanti) si escludono: altrimenti
        # abbasserebbero la mediana e nasconderebbero un recupero solo parziale.
        passati = [run["conteggi"][fonte] for run in storico
                   if isinstance(run.get("conteggi"), dict)
                   and isinstance(run["conteggi"].get(fonte), int) and run["conteggi"][fonte] > 0]

        if trovate == 0:
            # Fonti piccole (es. Capgemini Irlanda: 1 offerta) possono restare
            # davvero a zero: lì lo zero è solo da verificare, altrimenti la run
            # risulterebbe fallita (con email di errore da GitHub) ogni giorno.
            # Fonte nuova: comparsa da meno di una settimana e mai con offerte.
            # (Una fonte rotta da sempre resta bloccante dopo 7 giorni.)
            presenze = sum(1 for run in storico
                           if isinstance(run.get("conteggi"), dict) and fonte in run["conteggi"])
            fonte_nuova = bool(storico) and not passati and presenze < GIORNI_FONTE_NUOVA
            if fonte_nuova:
                problemi.append(("sospetto", fonte,
                                 "0 offerte trovate (fonte aggiunta da poco): da verificare"))
            elif passati and _mediana(passati) < SOGLIA_FONTE_PICCOLA:
                problemi.append(("sospetto", fonte,
                                 f"0 offerte trovate (di solito {_mediana(passati):.0f}): "
                                 "possibile, ma da verificare"))
            else:
                problemi.append(("bloccante", fonte,
                                 "0 offerte trovate — scraper probabilmente rotto "
                                 "(selettori cambiati, sito irraggiungibile o filtro non più valido)"))
            continue

        if len(passati) >= STORICO_MIN_RUN:
            med = _mediana(passati)
            if med > 0 and trovate < med * SOGLIA_CALO:
                problemi.append(("sospetto", fonte,
                                 f"{trovate} offerte contro una mediana storica di {med:.0f} "
                                 f"(-{100*(1-trovate/med):.0f}%) — possibile cambio di struttura del sito"))

        # Copertura: il sito dichiara più offerte di quante ne abbiamo raccolte
        if fonte in COPERTURA:
            raccolte, dichiarate = COPERTURA[fonte]
            if dichiarate and raccolte < dichiarate * SOGLIA_COPERTURA:
                problemi.append(("sospetto", fonte,
                                 f"raccolte {raccolte} offerte su {dichiarate} dichiarate dal sito — "
                                 "raccolta incompleta: le mancanti potrebbero comparire nei prossimi "
                                 "giorni come false 'nuove'"))

        # Deduplica: con uno storico già presente, quasi tutto "nuovo" è anomalo
        nuove = nuove_per_fonte.get(fonte, 0)
        if passati and trovate > 0 and (nuove / trovate) > SOGLIA_NUOVE_ANOMALE and nuove > 5:
            problemi.append(("sospetto", fonte,
                             f"{nuove} nuove su {trovate} trovate ({100*nuove/trovate:.0f}%) — "
                             "possibile deduplica non funzionante (URL instabili o ID che cambiano)"))

    return problemi

# ============================================================
# 🔧  UTILITIES HTTP
# ============================================================

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/124.0.0.0 Safari/537.36"
    ),
    "Accept": "application/json, text/html, */*",
    "Accept-Language": "it-IT,it;q=0.9,en;q=0.8",
}

def ts_ms_to_str(ts):
    try:
        return datetime.fromtimestamp(int(ts) / 1000).strftime("%Y-%m-%d")
    except:
        return ""

def _crea_sessione():
    """Sessione HTTP con retry automatico sugli errori temporanei (connessione
    caduta, 429, 5xx), con attesa crescente (1s, 2s, 4s) e rispetto di
    Retry-After. Senza retry un singolo 502 faceva perdere una fonte intera
    o troncava la paginazione a metà (le offerte saltate tornavano poi come
    false "nuove"). Anche i POST si ripetono: qui sono tutte ricerche, senza
    effetti collaterali."""
    from requests.adapters import HTTPAdapter
    from urllib3.util.retry import Retry
    retry = Retry(total=3, connect=3, read=3, status=3, backoff_factor=1,
                  status_forcelist=(429, 500, 502, 503, 504),
                  allowed_methods=None,            # None = tutti i metodi, POST compreso
                  respect_retry_after_header=True, raise_on_status=False)
    s = requests.Session()
    adapter = HTTPAdapter(max_retries=retry, pool_maxsize=10)
    s.mount("https://", adapter)
    s.mount("http://", adapter)
    return s

SESSION = _crea_sessione()

def http_get(url, **kw):
    try:
        headers = {**HEADERS, **kw.pop("headers", {})}
        timeout = kw.pop("timeout", 15)
        r = SESSION.get(url, headers=headers, timeout=timeout, **kw)
        r.raise_for_status()
        return r
    except Exception as e:
        print(f"    ⚠️  GET {url[:70]}... → {e}")
        return None

def http_post(url, **kw):
    try:
        headers = {**HEADERS, **kw.pop("headers", {})}
        timeout = kw.pop("timeout", 15)
        r = SESSION.post(url, headers=headers, timeout=timeout, **kw)
        r.raise_for_status()
        return r
    except Exception as e:
        print(f"    ⚠️  POST {url[:70]}... → {e}")
        return None

def _json(r):
    """JSON della risposta, o None se la risposta manca o non è JSON valido."""
    if r is None:
        return None
    try:
        return r.json()
    except ValueError:
        print(f"    ⚠️  Risposta non JSON da {r.url[:70]}...")
        return None

# Tetto di sicurezza per le paginazioni "finché ci sono risultati": se un sito
# risponde a una pagina oltre l'ultima ripetendo l'ultima (o la prima) pagina,
# senza un tetto il ciclo non terminerebbe mai e la run resterebbe appesa.
MAX_PAGINE = 100

# ============================================================
# 🌐  PLAYWRIGHT HELPERS
# ============================================================

def _pw_get_html(url, wait_selector=None, wait_ms=5000):
    if not PLAYWRIGHT_OK:
        return None
    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True, args=["--no-sandbox", "--disable-dev-shm-usage"])
            ctx  = browser.new_context(user_agent=HEADERS["User-Agent"], locale="it-IT")
            page = ctx.new_page()
            page.goto(url, wait_until="networkidle", timeout=45_000)
            if wait_selector:
                try:
                    page.wait_for_selector(wait_selector, timeout=15_000)
                except PWTimeout:
                    pass
            page.wait_for_timeout(wait_ms)
            html = page.content()
            browser.close()
            return html
    except Exception as e:
        print(f"    ⚠️  Playwright HTML error: {e}")
        return None

def _pw_intercept_json(url, api_pattern, wait_ms=8000):
    if not PLAYWRIGHT_OK:
        return None
    captured = []
    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True, args=["--no-sandbox", "--disable-dev-shm-usage"])
            ctx  = browser.new_context(user_agent=HEADERS["User-Agent"], locale="it-IT")
            page = ctx.new_page()
            def on_response(resp):
                if re.search(api_pattern, resp.url, re.I):
                    try:
                        data = resp.json()
                        captured.append(data)
                    except:
                        pass
            page.on("response", on_response)
            page.goto(url, wait_until="networkidle", timeout=45_000)
            page.wait_for_timeout(wait_ms)
            browser.close()
    except Exception as e:
        print(f"    ⚠️  Playwright intercept error: {e}")
    if not captured:
        return None
    return max(captured, key=lambda d: len(d) if isinstance(d, list) else
               len(d.get("jobs") or d.get("positions") or d.get("jobList") or []))

# ============================================================
#  🏢  EY  —  Yello ATS  (requests)
#
#  ATS: Yello.
#  NOTA (agosto 2026): il filtro per paese via field_245[] NON funziona più
#  — il server ignora il parametro e restituisce sempre il feed globale.
#  Si usa quindi la ricerca testuale ?query=<città>, iterando sulle città
#  EY di Italia e Belgio.
#
#  NOTA (ottobre 2026): ogni ricerca restituisce 25 risultati per pagina.
#  &page=N viene ignorato, ma il sito usa &page_number=N (trovato nel JS
#  della job board, funzione di infinite scroll) e quello FUNZIONA.
#  Si paginano quindi tutte le pagine di ogni città: prima il vecchio
#  metodo a parole chiave raccoglieva ad es. 39 offerte su 62 a Diegem.
#
#  L'endpoint risponde con JSON {"html": "...", "display_count_text": "N Risultati"};
#  il totale è valorizzato solo a pagina 1 (dalla 2 in poi vale "-1").
# ============================================================

# Città EY in Italia e Belgio usate come termini di ricerca.
EY_CITTA = [
    # Italia
    ("milano", "Italia"), ("roma", "Italia"), ("torino", "Italia"),
    ("bologna", "Italia"), ("napoli", "Italia"), ("padova", "Italia"),
    ("firenze", "Italia"), ("genova", "Italia"), ("brescia", "Italia"),
    ("verona", "Italia"), ("bari", "Italia"), ("treviso", "Italia"),
    ("ancona", "Italia"), ("bergamo", "Italia"),
    # Aggiunte a ottobre 2026 dopo la verifica di completezza (verifica_siti.py):
    # c'erano offerte a Trieste e Siena che nessuna ricerca trovava. Le ricerche
    # per paese ("italia", "italy") coprono le sedi minori non elencate; le
    # offerte estere che ne escono vengono scartate dal controllo del paese.
    ("trieste", "Italia"), ("siena", "Italia"), ("cagliari", "Italia"),
    ("palermo", "Italia"), ("catania", "Italia"), ("pescara", "Italia"),
    ("perugia", "Italia"), ("italia", "Italia"), ("italy", "Italia"),
    # Belgio
    ("brussels", "Belgio"), ("bruxelles", "Belgio"), ("antwerp", "Belgio"),
    ("antwerpen", "Belgio"), ("ghent", "Belgio"), ("gent", "Belgio"),
    ("liege", "Belgio"), ("diegem", "Belgio"), ("hasselt", "Belgio"),
    # Aggiunte a ottobre 2026: offerte a Tournai e Gosselies non trovate
    ("tournai", "Belgio"), ("gosselies", "Belgio"), ("charleroi", "Belgio"),
    ("namur", "Belgio"), ("mons", "Belgio"), ("leuven", "Belgio"),
    ("mechelen", "Belgio"), ("belgium", "Belgio"), ("belgique", "Belgio"),
]

EY_BOARD_ID = "c1riT--B2O-KySgYWsZO1Q"

# Riconosce la sede nel titolo dell'offerta (solo parole intere: "roma" non
# deve scattare su "Romania", "gent" non su "agent").
EY_SEDE_RE = re.compile(
    r"\b(" + "|".join(sorted({c for c, _ in EY_CITTA
                               if c not in ("italia", "italy", "belgium", "belgique")},
                              key=len, reverse=True)) + r")\b", re.I)

_MESI_IT = {"gennaio": 1, "febbraio": 2, "marzo": 3, "aprile": 4, "maggio": 5, "giugno": 6,
            "luglio": 7, "agosto": 8, "settembre": 9, "ottobre": 10, "novembre": 11, "dicembre": 12}

def _ey_data(testo):
    """Yello mostra "Nuovo" per le offerte recentissime e "26 Marzo" (senza anno)
    per le altre. Si converte in AAAA-MM-GG come le altre fonti; l'anno è quello
    corrente, o il precedente se la data risulterebbe nel futuro."""
    t = (testo or "").strip().lower()
    oggi = datetime.now()
    if t in ("nuovo", "new", "oggi", "today"):
        return oggi.strftime("%Y-%m-%d")
    m = re.match(r"(\d{1,2})\s+([a-zà-ü]+)", t)
    if m and m.group(2) in _MESI_IT:
        try:
            d = datetime(oggi.year, _MESI_IT[m.group(2)], int(m.group(1)))
            if d > oggi + timedelta(days=1):
                d = d.replace(year=oggi.year - 1)
            return d.strftime("%Y-%m-%d")
        except ValueError:
            pass
    return testo or ""

def scrape_ey():
    print("🔍 EY (Yello, requests)...")
    BASE = "https://eyglobal.yello.co/job_boards/c1riT--B2O-KySgYWsZO1Q"
    ey_headers = {**HEADERS, "X-Requested-With": "XMLHttpRequest",
                  "Accept": "application/json, text/javascript, */*"}
    MAX_PAGINE_EY = 40   # tetto di sicurezza per città (~1000 offerte)

    risultati = []
    tot_dichiarate = tot_raccolte = 0

    for citta, paese in EY_CITTA:
        raccolti   = {}     # chiave (req id o url) → offerta
        dichiarato = None
        for pagina in range(1, MAX_PAGINE_EY + 1):
            url = f"{BASE}/search?query={citta}&locale=it&page_number={pagina}"
            j = _json(http_get(url, headers=ey_headers))
            if not isinstance(j, dict):
                break
            if pagina == 1:
                m = re.search(r"(\d+)", j.get("display_count_text", "") or "")
                dichiarato = int(m.group(1)) if m else None

            soup  = BeautifulSoup(j.get("html", ""), "lxml")
            nuovi = 0
            for item in soup.select("li.search-results__item"):
                a = item.select_one("a.search-results__req_title")
                if not a:
                    continue
                href = a.get("href", "")
                # NOTA (ottobre 2026): Yello restituisce lo STESSO annuncio a volte
                # con "&locale=it" nell'href e a volte senza. Poiché l'ID si calcola
                # dall'URL, l'offerta cambiava ID e tornava come falsa "nuova".
                # Si ricostruisce quindi sempre l'URL in forma canonica dallo slug.
                m_slug = re.search(r"/jobs/([^/?#]+)", href)
                if m_slug:
                    href = (f"https://eyglobal.yello.co/jobs/{m_slug.group(1)}"
                            f"?job_board_id={EY_BOARD_ID}&locale=it")
                elif href and not href.startswith("http"):
                    href = "https://eyglobal.yello.co" + href
                span      = item.select_one("div span")
                posted_el = item.select_one(".search-results__post-time")
                req_id    = span.get_text(strip=True) if span else ""
                chiave    = req_id or href
                if chiave in raccolti:
                    continue
                titolo = a.get_text(strip=True)
                # La ricerca per città trova anche offerte di altre sedi (la città
                # compare nel testo): se il titolo nomina una sede, si usa quella.
                m_sede = EY_SEDE_RE.search(titolo)
                sede   = m_sede.group(1).capitalize() if m_sede else citta.capitalize()
                raccolti[chiave] = {
                    "titolo":   titolo,
                    "location": f"EY {paese} · {sede}",
                    "url":      href,
                    "data":     _ey_data(posted_el.get_text(strip=True) if posted_el else ""),
                }
                nuovi += 1
            time.sleep(0.2)
            if nuovi == 0:                                   # pagina vuota o ripetuta → fine
                break
            if dichiarato and len(raccolti) >= dichiarato:  # raccolto tutto
                break

        if dichiarato:
            tot_dichiarate += dichiarato
            tot_raccolte   += min(len(raccolti), dichiarato)
            if len(raccolti) < dichiarato:
                print(f"    ⚠️  EY {citta}: raccolte {len(raccolti)} su {dichiarato} dichiarate")
        risultati.extend(raccolti.items())

    # De-duplica tra città (la stessa offerta può uscire da più ricerche)
    visti, deduped = set(), []
    for chiave, offerta in risultati:
        if chiave in visti:
            continue
        visti.add(chiave)
        deduped.append(offerta)

    registra_copertura("EY", tot_raccolte, tot_dichiarate)

    # NOTA (ottobre 2026): la ricerca per città è testuale, quindi trova anche
    # offerte ESTERE che nominano la città nel testo (es. "Naples" → un MBA
    # Intern negli USA uscito nella ricerca "napoli"). Si legge quindi la
    # pagina di ogni offerta, che riporta paese ("Paese / regione") e sede
    # precisa (es. "ITA-Roma"), e si tengono solo Italia e Belgio.
    from concurrent.futures import ThreadPoolExecutor
    with ThreadPoolExecutor(max_workers=6) as pool:
        dettagli = list(pool.map(_ey_dettaglio, [o["url"] for o in deduped]))

    filtrate, escluse, ignote = [], 0, 0
    for offerta, (paese_det, sede_det) in zip(deduped, dettagli):
        if paese_det is None:
            ignote += 1                       # pagina non letta: si tiene l'offerta
            filtrate.append(offerta)
            continue
        paese_it = EY_PAESI_OK.get(paese_det.strip().lower())
        if not paese_it:
            escluse += 1
            continue
        if sede_det:
            offerta["location"] = f"EY {paese_it} · {sede_det}"
        filtrate.append(offerta)
    if escluse:
        print(f"    → escluse {escluse} offerte fuori Italia/Belgio")
    if ignote:
        print(f"    ⚠️  EY: {ignote} pagine offerta non lette (tenute senza verifica del paese)")

    print(f"   → {len(filtrate)} offerte trovate")
    return filtrate

# Nomi del paese come appaiono sulla pagina Yello (locale=it, con varianti inglesi).
EY_PAESI_OK = {"italia": "Italia", "italy": "Italia",
               "belgio": "Belgio", "belgium": "Belgio", "belgique": "Belgio", "belgië": "Belgio"}

def _ey_dettaglio(url):
    """Legge la pagina dell'offerta EY. Ritorna (paese, sede) oppure (None, None)
    se la pagina non è leggibile. Sede: es. "ITA-Roma, ITA-Milano" → "Roma, Milano"."""
    for tentativo in range(2):
        try:
            r = SESSION.get(url, headers=HEADERS, timeout=20)
            r.raise_for_status()
            soup = BeautifulSoup(r.text, "lxml")
            paese = None
            for g in soup.select(".secondary-details__group"):
                t = g.select_one(".secondary-details__title")
                c = g.select_one(".secondary-details__content")
                if t and c and re.search(r"paese|country", t.get_text(), re.I):
                    paese = c.get_text(" ", strip=True)
            spans = soup.select(".details-top__title span")
            sede = spans[1].get_text(strip=True) if len(spans) > 1 else ""
            sede = ", ".join(dict.fromkeys(
                re.sub(r"^[A-Z]{3}-", "", x.strip()) for x in sede.split(",") if x.strip()))
            if paese:
                return paese, sede
        except Exception:
            pass
        time.sleep(1)
    return None, None

# ============================================================
# 🏢  PwC ITALIA  —  Phenom People
#
#  NOTA (ottobre 2026): la paginazione ?from=N (10 per pagina) NON è
#  affidabile: Phenom restituisce i risultati in un ordine diverso a ogni
#  richiesta, le pagine si sovrappongono e ogni run perdeva 30-50 offerte
#  DIVERSE su ~340. Quelle saltate riemergevano poi come false "nuove"
#  (es. offerte pubblicate a luglio segnalate a ottobre).
#  Soluzione: l'endpoint POST /widgets accetta "size" alto e restituisce
#  TUTTE le offerte in un'unica richiesta, in modo stabile.
#  Gli URL (applyUrl di Workday) sono identici a quelli del metodo vecchio,
#  quindi gli ID già salvati in seen_jobs.json restano validi.
# ============================================================

def _pwc_italia_requests(BASE):
    body = {"lang": "it_it", "deviceType": "desktop", "country": "it",
            "pageName": "search-results", "ddoKey": "refineSearch", "sortBy": "",
            "subsearch": "", "from": 0, "jobs": True, "counts": True,
            "all_fields": ["category", "country", "state", "city", "type"],
            "size": 1000, "clearAll": False, "jdsource": "facets",
            "isSliderEnable": False, "pageId": "page20", "siteType": "external",
            "keywords": "", "global": True, "selected_fields": {}, "locationData": {}}
    r = http_post(f"{BASE}/widgets", json=body, timeout=30,
                  headers={"Content-Type": "application/json", "Accept": "application/json"})
    if not r:
        return []
    try:
        d = r.json()["refineSearch"]
        jobs = d["data"]["jobs"]
        totale = d.get("totalHits")
    except Exception as e:
        print(f"    ⚠️  Risposta widgets PwC Italia non valida: {e}")
        return []

    out, visti = [], set()
    for j in jobs:
        link = j.get("applyUrl") or j.get("url") or ""
        if link and not link.startswith("http"): link = BASE + link
        chiave = j.get("jobId") or link
        if chiave in visti:
            continue
        visti.add(chiave)
        out.append({"titolo": j.get("title") or "N/D",
                    "location": j.get("cityState") or j.get("city") or j.get("location") or "",
                    "url": _senza_apply(link),   # pagina dell'offerta
                    "_id_src": link,             # ID invariato rispetto al passato
                    "data": (j.get("postedDate") or j.get("dateCreated") or "")[:10]})
    registra_copertura("PwC Italia", len(out), totale)
    return out

def scrape_pwc_italia():
    print("🔍 PwC Italia (Phenom widgets + fallback Playwright)...")
    BASE = "https://jobs-it.pwc.com"
    risultati = _pwc_italia_requests(BASE)
    if risultati:
        print(f"   → {len(risultati)} offerte trovate")
        return risultati

    if not PLAYWRIGHT_OK:
        print("    ⚠️  requests senza risultati e Playwright non disponibile")
        return risultati

    def _estrai_array_bilanciato(testo, chiave):
        # Conta l'apertura/chiusura delle parentesi quadre per trovare la fine
        # reale dell'array (gli oggetti job contengono array annidati).
        m = re.search(r'"%s"\s*:\s*\[' % re.escape(chiave), testo)
        if not m:
            return None
        start = m.end() - 1
        depth = 0
        for i in range(start, len(testo)):
            if testo[i] == '[':
                depth += 1
            elif testo[i] == ']':
                depth -= 1
                if depth == 0:
                    return testo[start:i + 1]
        return None

    def _da_html(html):
        out  = []
        soup = BeautifulSoup(html, "lxml")
        for script in soup.find_all("script"):
            raw = script.string or ""
            for chiave in ["jobs", "jobList", "positions"]:
                array_raw = _estrai_array_bilanciato(raw, chiave)
                if array_raw:
                    try:
                        jobs = json.loads(array_raw)
                        for j in jobs:
                            if not isinstance(j, dict): continue
                            link = j.get("applyUrl") or j.get("url") or j.get("jobUrl") or ""
                            if link and not link.startswith("http"): link = BASE + link
                            out.append({"titolo": j.get("title") or j.get("jobTitle") or "N/D",
                                         "location": j.get("city") or j.get("location") or "",
                                         "url": _senza_apply(link), "_id_src": link,
                                         "data": ""})
                        if out: return out
                    except: pass
        for card in soup.select("[data-ph-at-id*='job'],[class*='job-list-item'],"
                                 "[class*='job-card'],[class*='JobCard']"):
            t = card.select_one("[data-ph-at-id*='title'],h2,h3,[class*='title']")
            a = card.select_one("a[href]")
            if not t: continue
            href = a["href"] if a else ""
            if href and not href.startswith("http"): href = BASE + href
            out.append({"titolo": t.get_text(strip=True), "location": "",
                         "url": href, "data": ""})
        return out

    print("    → Playwright intercept XHR PwC Italia...")
    data = _pw_intercept_json(
        f"{BASE}/it/it/search-results",
        api_pattern=r"(phenom|/jobs\?|/search\?|positions|typeahead)",
        wait_ms=9000,
    )
    if data:
        jobs = (data.get("jobs") or data.get("positions") or
                data.get("jobList") or (data.get("data") or {}).get("jobs") or [])
        for j in jobs:
            link = j.get("applyUrl") or j.get("url") or j.get("jobUrl") or ""
            if link and not link.startswith("http"): link = BASE + link
            risultati.append({"titolo": j.get("title") or j.get("jobTitle") or "N/D",
                               "location": j.get("city") or j.get("location") or "",
                               "url": _senza_apply(link), "_id_src": link, "data": ""})

    if not risultati:
        print("    → Playwright HTML PwC Italia...")
        html = _pw_get_html(
            f"{BASE}/it/it/search-results",
            wait_selector="[data-ph-at-id*='job'],[class*='job-list-item'],[class*='JobCard']",
            wait_ms=7000,
        )
        if html: risultati = _da_html(html)

    print(f"   → {len(risultati)} offerte trovate")
    return risultati

# ============================================================
# 🛠️  WORKDAY: chiamate API robuste ai 429
#
#  NOTA (novembre 2026): Workday risponde HTTP 429 (rate limit) agli IP dei
#  runner GitHub anche per PwC (pwc.wd3) e Deloitte Irlanda (deloitteie.wd3),
#  non solo per Accenture: il 20/11 PwC Belgio/Lussemburgo/Irlanda/Paesi Bassi e
#  Deloitte Irlanda sono finiti a 0 offerte. Ora ogni chiamata ha poche attese
#  crescenti e, se l'host resta bloccato, le stesse chiamate API si ripetono
#  dentro un browser Playwright (stesso dominio, cookie reali), come per
#  Accenture. Un host bloccato una volta va diretto al browser per il resto della
#  run, così le 4 fonti PwC non ripetono le stesse attese.
# ============================================================

WORKDAY_ATTESE = (0, 5, 20, 45)    # secondi prima di ogni tentativo via requests
_WORKDAY_BLOCCATI = set()          # host che hanno risposto 429 a tutti i tentativi
_WORKDAY_FACET = {}                # (host, tenant, site) → facets (uguali per tutti i paesi)

def _workday_post(host, tenant, site, body):
    """POST all'API CXS di Workday con attese crescenti sui 429/5xx.
    Ritorna il JSON, oppure None (host segnato come bloccato se è un 429)."""
    if host in _WORKDAY_BLOCCATI:
        return None
    api = f"https://{host}/wday/cxs/{tenant}/{site}/jobs"
    h = {**HEADERS, "Content-Type": "application/json", "Accept": "application/json",
         "Origin": f"https://{host}", "Referer": f"https://{host}/en-US/{site}"}
    ultimo = None
    for attesa in WORKDAY_ATTESE:
        time.sleep(attesa)
        try:
            r = requests.post(api, headers=h, json=body, timeout=20)
        except (requests.ConnectionError, requests.Timeout) as e:
            ultimo = str(e)
            continue
        if r.status_code == 429 or r.status_code >= 500:
            ultimo = f"HTTP {r.status_code}"
            continue
        try:
            r.raise_for_status()
            return r.json()
        except Exception as e:
            print(f"    ⚠️  Workday {host}/{site} → {e}")
            return None
    print(f"    ⚠️  Workday {host}/{site} → {ultimo} dopo {len(WORKDAY_ATTESE)} tentativi")
    if ultimo == "HTTP 429":
        _WORKDAY_BLOCCATI.add(host)
    return None

_WORKDAY_JS = """async ([api, filtro, limit, soloFacet]) => {
    let out = [], offset = 0, total = null, facets = null, tentativi = 0;
    while (true) {
        const r = await fetch(api, {method:'POST',
            headers:{'Content-Type':'application/json','Accept':'application/json'},
            body: JSON.stringify(Object.assign({}, filtro, {limit, offset}))});
        if ((r.status === 429 || r.status >= 500) && tentativi < 4) {   // rate limit: aspetta e riprova
            tentativi++;
            await new Promise(res => setTimeout(res, 15000 * tentativi));
            continue;
        }
        if (!r.ok) return {status: r.status, total, facets, jobs: out};
        tentativi = 0;
        const d = await r.json();
        if (total === null) { total = d.total || 0; facets = d.facets || []; }
        if (soloFacet || !d.jobPostings || !d.jobPostings.length) break;
        out.push(...d.jobPostings);
        offset += d.jobPostings.length;
        if (offset >= total) break;
        await new Promise(res => setTimeout(res, 1500));
    }
    return {status: 200, total, facets, jobs: out};
}"""

def _workday_browser(host, tenant, site, filtro, solo_facet=False):
    """Le stesse chiamate API dentro un browser reale. Ritorna (jobs, total, facets)."""
    if not PLAYWRIGHT_OK:
        return [], None, None
    print(f"    → Workday {host}/{site}: provo dal browser (Playwright)...")
    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True, args=["--no-sandbox", "--disable-dev-shm-usage"])
            ctx  = browser.new_context(user_agent=HEADERS["User-Agent"], locale="en-US")
            page = ctx.new_page()
            page.goto(f"https://{host}/en-US/{site}", wait_until="domcontentloaded", timeout=45_000)
            res = page.evaluate(_WORKDAY_JS, [f"/wday/cxs/{tenant}/{site}/jobs", filtro,
                                              1 if solo_facet else 20, solo_facet])
            browser.close()
    except Exception as e:
        print(f"    ⚠️  Playwright Workday {host}/{site}: {e}")
        return [], None, None
    if not isinstance(res, dict):
        return [], None, None
    if res.get("status") != 200:
        print(f"    ⚠️  Workday {host}/{site} via browser → HTTP {res.get('status')}")
    return res.get("jobs") or [], res.get("total"), res.get("facets")

def _workday_facets(host, tenant, site):
    """Facet del career site (sedi ecc.), letti una volta per run."""
    chiave = (host, tenant, site)
    if chiave not in _WORKDAY_FACET:
        d = _workday_post(host, tenant, site, {"appliedFacets": {}, "limit": 1, "offset": 0, "searchText": ""})
        facets = d.get("facets") if isinstance(d, dict) else None
        if facets is None:
            _, _, facets = _workday_browser(host, tenant, site, {"appliedFacets": {}, "searchText": ""},
                                            solo_facet=True)
        if facets:
            _WORKDAY_FACET[chiave] = facets
        return facets or []
    return _WORKDAY_FACET[chiave]

def _workday_tutte(host, tenant, site, filtro):
    """Tutte le righe di una ricerca Workday (20 per pagina): (jobPostings, totale).
    Se requests non arriva al totale dichiarato (429 a metà) si ripete dal
    browser: le offerte saltate tornerebbero domani come false "nuove"."""
    jobs, offset, totale = [], 0, None
    for _ in range(MAX_PAGINE):
        d = _workday_post(host, tenant, site, {**filtro, "limit": 20, "offset": offset})
        if not isinstance(d, dict):
            break
        if totale is None:
            totale = d.get("total") or 0
        posts = d.get("jobPostings") or []
        if not posts:
            break
        jobs += posts
        offset += len(posts)
        if offset >= totale:
            break
        time.sleep(1)
    if totale is None or len(jobs) < totale:
        if jobs:
            print(f"    → Workday {host}/{site}: {len(jobs)} su {totale} via requests")
        jobs_pw, tot_pw, _ = _workday_browser(host, tenant, site, filtro)
        if len(jobs_pw) > len(jobs):
            jobs, totale = jobs_pw, tot_pw
    return jobs, totale or 0

# ============================================================
# 🏢  PwC BELGIO  —  Workday API (fallback: var jsondata su pwc.be)
#
#  ATS: Workday (pwc.wd3.myworkdayjobs.com).
#  La pagina pwc.be risponde 403 ai bot: si interroga direttamente
#  l'API Workday (CXS) dei due career site PwC, filtrando per Belgio.
# ============================================================

# Sedi belghe riconosciute nel facet "locations" di Workday (parole intere).
PWC_BE_SEDI = re.compile(
    r"\b(brussels|bruxelles|brussel|diegem|zaventem|antwerp|antwerpen|anvers|ghent|gent|"
    r"gand|li[eè]ge|luik|hasselt|kortrijk|courtrai|namur|namen|leuven|louvain|mechelen|"
    r"malines|charleroi|mons|bruges|brugge|belgium|belgique|belgi[eë])\b", re.I)

# Sedi riconosciute nel facet "locations" di Workday per gli altri paesi.
# Belfast (Irlanda del Nord) è Regno Unito: non rientra in "Irlanda".
PWC_SEDI = {
    "Belgio":      (PWC_BE_SEDI, "Belgium"),
    "Lussemburgo": (re.compile(r"\b(luxembourg|luxemburg|kirchberg|leudelange)\b", re.I), "Luxembourg"),
    "Irlanda":     (re.compile(r"\b(dublin|cork|limerick|galway|waterford|kilkenny|ireland)\b", re.I), "Ireland"),
    # NOTA (ottobre 2026): werkenbijpwc.nl rifiuta la connessione e pwc.nl blocca
    # gli accessi automatici. Dal Workday globale arrivano solo le offerte NL
    # pubblicate lì (poche): copertura parziale.
    "Paesi Bassi": (re.compile(r"\b(amsterdam|rotterdam|utrecht|eindhoven|groningen|zwolle|den haag|"
                               r"the hague|amstelveen|arnhem|maastricht|netherlands)\b", re.I), "Netherlands"),
}

def _pwc_belgio_workday(paese="Belgio"):
    """API Workday (CXS) dei due career site PwC, max 20 risultati a pagina.

    NOTA (ottobre 2026): prima si filtrava con searchText="Belgium", che
    perdeva ~20 offerte belghe su ~95 (es. 41 su 57 a Bruxelles) e includeva
    offerte estere (es. Brno). Ora si legge il facet "locations" e si
    selezionano gli ID delle sedi belghe: filtro esatto e completo.
    Se il facet non è leggibile si torna al vecchio filtro testuale."""
    host, tenant = "pwc.wd3.myworkdayjobs.com", "pwc"
    out, visti = [], set()
    tot_dichiarate = 0
    sedi_re, testo_paese = PWC_SEDI[paese]
    for site in ["Global_Campus_Careers", "Global_Experienced_Careers"]:
        # 1) ID delle sedi del paese dal facet "locations" (letto una volta per run)
        ids = [v["id"]
               for f in _workday_facets(host, tenant, site) if f.get("facetParameter") == "locationMainGroup"
               for g in f.get("values", []) if g.get("facetParameter") == "locations"
               for v in g.get("values", []) if sedi_re.search(v.get("descriptor", ""))]
        if ids:
            filtro = {"appliedFacets": {"locations": ids}, "searchText": ""}
        else:
            print(f"    ⚠️  Workday {site}: nessuna sede ({paese}) nel facet, uso il filtro testuale")
            filtro = {"appliedFacets": {}, "searchText": testo_paese}

        # 2) Paginazione
        jobs, totale = _workday_tutte(host, tenant, site, filtro)
        tot_dichiarate += totale
        for j in jobs:
            path = j.get("externalPath") or ""
            if not path or path in visti:
                continue
            visti.add(path)
            url_apply = f"https://{host}/{site}{path}/apply"
            out.append({"titolo": j.get("title") or "N/D",
                        "location": f"PwC {paese} · {j.get('locationsText')}" if paese != "Belgio" and j.get("locationsText")
                                    else (j.get("locationsText") or paese),
                        "url": _senza_apply(url_apply),   # pagina dell'offerta
                        "_id_src": url_apply,             # ID invariato rispetto al passato
                        "data": _workday_data(j.get("postedOn"))})
    registra_copertura(f"PwC {paese}", len(out), tot_dichiarate)
    return out

def scrape_pwc_paese(paese):
    """PwC Lussemburgo e Irlanda: stessi career site Workday globali del Belgio."""
    print(f"🔍 PwC {paese} (Workday API)...")
    risultati = _pwc_belgio_workday(paese)
    print(f"   → {len(risultati)} offerte trovate")
    return risultati

def scrape_pwc_belgio():
    print("🔍 PwC Belgio (Workday API)...")
    URL = "https://www.pwc.be/en/careers/students-graduates.html"
    risultati = _pwc_belgio_workday()
    if risultati:
        print(f"   → {len(risultati)} offerte trovate")
        return risultati
    print("    → Workday senza risultati, provo la pagina pwc.be...")

    r = http_get(URL)
    if not r:
        print("    ⚠️  Impossibile scaricare la pagina PwC Belgio")
        return risultati

    # Estrai var jsondata = [...] dalla pagina
    m = re.search(r'var\s+jsondata\s*=\s*(\[.+?\])\s*;', r.text, re.DOTALL)
    if m:
        try:
            jobs = json.loads(m.group(1))
            for j in jobs:
                if not isinstance(j, dict):
                    continue
                apply_url = j.get("apply") or j.get("url") or ""
                risultati.append({
                    "titolo":   j.get("title") or "N/D",
                    "location": j.get("location") or j.get("region") or "Belgio",
                    "url":      _senza_apply(apply_url),
                    "_id_src":  apply_url,
                    "data":     j.get("date") or "",
                })
            print(f"   → {len(risultati)} offerte trovate")
            return risultati
        except Exception as e:
            print(f"    ⚠️  Errore parsing jsondata: {e}")

    # Fallback Playwright se requests non trova jsondata
    if PLAYWRIGHT_OK:
        print("    → Playwright fallback PwC Belgio...")
        html = _pw_get_html(URL, wait_ms=6000)
        if html:
            m2 = re.search(r'var\s+jsondata\s*=\s*(\[.+?\])\s*;', html, re.DOTALL)
            if m2:
                try:
                    jobs = json.loads(m2.group(1))
                    for j in jobs:
                        if not isinstance(j, dict): continue
                        risultati.append({
                            "titolo":   j.get("title") or "N/D",
                            "location": j.get("location") or j.get("region") or "Belgio",
                            "url":      _senza_apply(j.get("apply") or j.get("url") or ""),
                            "_id_src":  j.get("apply") or j.get("url") or "",
                            "data":     j.get("date") or "",
                        })
                except Exception as e:
                    print(f"    ⚠️  Errore parsing jsondata (Playwright): {e}")

    print(f"   → {len(risultati)} offerte trovate")
    return risultati

# ============================================================
# 🏢  DELOITTE ITALIA  —  Avature ATS
#
#  NOTA (set 2026): il server ignora jobRecordsPerPage=50 e serve solo 6
#  card per pagina. L'offset avanza del numero REALE di card ricevute e ci
#  si ferma sul totale dichiarato ("1-6 of 215") o quando la pagina non
#  porta offerte nuove.
#
#  Filtri URL: 729=5946 è il paese (Italia; 5947 Grecia, 5948 Malta).
#  NOTA (ottobre 2026): c'era anche 731=[6470,6471], un filtro sul livello che
#  escludeva le ~20 offerte "Manager and above". Tolto: le altre fonti
#  includono già i Manager, che nell'email hanno l'etichetta "Manager".
# ============================================================

# Portali Avature di Deloitte: (base, filtri URL). Deloitte Belgio ha un
# portale tutto suo, quindi senza filtro paese.
DELOITTE_AVATURE = {
    "Italia": ("https://deloittecm.avature.net", "729=5946&729_format=1565&"),
    "Belgio": ("https://deloittebe.avature.net", ""),
}

def scrape_deloitte(paese="Italia"):
    print(f"🔍 Deloitte {paese} (Avature)...")
    base, filtri = DELOITTE_AVATURE[paese]
    risultati = []
    visti     = set()
    offset    = 0
    totale    = None

    for _ in range(150):   # tetto di sicurezza (~900 offerte)
        url = (f"{base}/en_US/careers/SearchJobs/?{filtri}"
               f"listFilterMode=1&jobRecordsPerPage=50&jobOffset={offset}")
        r = http_get(url)
        if not r: break
        if totale is None:
            m = re.search(r"\d+\s*-\s*\d+\s*of\s*(\d+)", r.text)
            totale = int(m.group(1)) if m else None
        soup  = BeautifulSoup(r.text, "lxml")
        cards = soup.select("h3 a[href*='/careers/JobDetail/']")
        if not cards: break
        nuovi = 0
        for a in cards:
            href = base + a["href"] if a["href"].startswith("/") else a["href"]
            if href in visti: continue
            visti.add(href); nuovi += 1
            ctx  = a.find_parent("li") or a.find_parent("tr") or a.find_parent("div")
            loc  = ""
            if ctx:
                loc_el = ctx.select_one("[class*='location'],[class*='city'],td:nth-child(2)")
                if loc_el: loc = loc_el.get_text(" ", strip=True)
            # Deloitte Belgio: la seconda colonna sono i pulsanti, non la sede
            if re.search(r"apply|share|email|linkedin", loc, re.I):
                loc = ""
            risultati.append({"titolo": a.get_text(strip=True),
                               "location": f"Deloitte {paese}" + (f" · {loc}" if loc else ""),
                               "url": href, "data": ""})
        if nuovi == 0: break
        offset += len(cards)
        if totale and offset >= totale: break
        time.sleep(0.4)

    registra_copertura(f"Deloitte {paese}", len(risultati), totale)
    print(f"   → {len(risultati)} offerte trovate")
    return risultati

# ============================================================
# 🏢  KPMG ITALIA  —  SAP SuccessFactors
#
#  Lista HTML a tabella. Paginazione: startrow=0, 5, 10, 15...
#  Fine: quando la pagina non contiene più righe nella tabella.
# ============================================================

def scrape_kpmg():
    print("🔍 KPMG Italia (SAP SuccessFactors)...")
    BASE_URL  = "https://careers.kpmg.it/search/"
    STEP      = 5
    risultati = []
    visti     = set()
    startrow  = 0

    for _ in range(400):   # tetto di sicurezza (~2000 offerte con 5 per pagina)
        url = (f"{BASE_URL}?q=&sortColumn=referencedate&sortDirection=desc"
               f"&startrow={startrow}")
        r = http_get(url)
        if not r:
            break
        soup = BeautifulSoup(r.text, "lxml")
        rows = soup.select("table#searchresults tbody tr")
        if not rows:
            rows = soup.select("table.table tbody tr")
        if not rows:
            break

        nuovi = 0
        for row in rows:
            cols = row.select("td")
            if len(cols) < 2:
                continue
            link_el = cols[0].select_one("a")
            if not link_el:
                continue
            href = link_el.get("href", "")
            if href and not href.startswith("http"):
                href = "https://careers.kpmg.it" + href
            if href in visti:
                continue
            visti.add(href)
            nuovi += 1
            data = ""
            for col in cols:
                cls = " ".join(col.get("class", []))
                if "date" in cls.lower() or "colDate" in cls:
                    data = col.get_text(strip=True)
                    break
            if not data and len(cols) >= 3:
                data = cols[-1].get_text(strip=True)

            risultati.append({
                "titolo":   link_el.get_text(strip=True),
                "location": cols[1].get_text(strip=True) if len(cols) >= 2 else "Italia",
                "url":      href,
                "data":     data,
            })

        # Pagina che non porta offerte nuove (es. il sito ripete l'ultima pagina
        # oltre la fine): ci si ferma invece di girare all'infinito.
        if nuovi == 0:
            break
        startrow += STEP
        if len(rows) < STEP:
            break
        time.sleep(0.3)

    print(f"   → {len(risultati)} offerte trovate")
    return risultati

# ============================================================
# 🏢  PORTALI SuccessFactors "classici" (tabella tr.data-row)
#
#  Usati da EY (careers.ey.com, posizioni experienced in tutti i paesi) e da
#  KPMG Belgio (ema-careers.kpmg.com). Ogni pagina ha 25-50 righe con
#  a.jobTitle-link e span.jobLocation ("Limerick, IE"); paginazione con
#  &startrow=N; il totale è in "1 – 25 of 155".
# ============================================================

def _sf_classico(base, ricerca, nome, sigla_paese=None, totali=None):
    """Tutte le offerte di una ricerca SuccessFactors. Con sigla_paese ("IE")
    si tengono solo le righe con sede in quel paese: le offerte multi-sede
    possono mostrare una sede principale estera (es. "Hoboken, NJ" nella
    ricerca Paesi Bassi). Con totali (lista) il totale dichiarato e le
    escluse vengono aggiunti lì invece di registrare la copertura: serve a
    chi somma più ricerche sulla stessa fonte."""
    out, visti, totale, startrow, escluse = [], set(), None, 0, 0
    for _ in range(MAX_PAGINE):
        r = http_get(f"{base}{ricerca}&startrow={startrow}")
        if not r:
            break
        if totale is None:
            m = re.search(r"\d+\s*[–-]\s*\d+\s*(?:of|di|van|sur)\s*([\d.,]+)",
                          BeautifulSoup(r.text, "lxml").get_text(" ", strip=True))
            totale = int(re.sub(r"\D", "", m.group(1))) if m else None
        soup = BeautifulSoup(r.text, "lxml")
        righe = soup.select("tr.data-row")
        if not righe:
            break
        nuove = 0
        for tr in righe:
            a = tr.select_one("a.jobTitle-link")
            if not a:
                continue
            href = a.get("href", "")
            if href and not href.startswith("http"):
                href = base + href
            if href in visti:
                continue
            visti.add(href)
            nuove += 1
            loc_el  = tr.select_one(".jobLocation")
            data_el = tr.select_one(".jobDate, .colDate")
            loc = loc_el.get_text(" ", strip=True) if loc_el else ""
            loc = re.sub(r"\s*\+\d+\s*more.*$", "", loc)
            if sigla_paese and loc and not re.search(rf",\s*{sigla_paese}\b", loc):
                escluse += 1
                continue
            citta = loc.split(",")[0].strip()          # "Milano, IT, 20123" → "Milano"
            out.append({"titolo":   a.get_text(strip=True),
                        "location": nome + (f" · {citta}" if citta else ""),
                        "url":      href,
                        "data":     data_el.get_text(strip=True) if data_el else ""})
        if nuove == 0:
            break
        startrow += len(righe)
        if totale and startrow >= totale:
            break
        time.sleep(0.4)
    if escluse:
        print(f"    → escluse {escluse} offerte con sede principale fuori dal paese")
    if totali is not None:
        totali.append((totale, escluse))
    else:
        registra_copertura(nome, len(out) + escluse, totale)
    return out

# Sigla paese del filtro di careers.ey.com
EY_SF_PAESI = {"Italia": "IT", "Belgio": "BE", "Lussemburgo": "LU", "Irlanda": "IE", "Paesi Bassi": "NL"}

def _titolo_norm(t):
    """Titolo confrontabile tra portali: minuscolo, senza la città finale
    ("Senior Consultant - Milano" ≈ "Senior Consultant")."""
    t = (t or "").lower()
    t = re.sub(r"\s*[-–|,]\s*(milano|roma|torino|bologna|napoli|padova|firenze|genova|bari|verona|"
               r"brescia|treviso|ancona|bergamo|trieste|siena|diegem|brussels|bruxelles|antwerp|"
               r"antwerpen|ghent|gent|liege|liège|hasselt)\b.*$", "", t)
    return re.sub(r"[^a-z0-9]+", " ", t).strip()

def scrape_ey_experienced(paese):
    """EY: careers.ey.com è il portale delle posizioni experienced (il board
    Yello letto da scrape_ey è soprattutto per neolaureati e stage)."""
    nome = f"EY {paese}"
    print(f"🔍 {nome} (careers.ey.com)...")
    sigla = EY_SF_PAESI[paese]
    out = _sf_classico("https://careers.ey.com", f"/ey/search/?q=&optionsFacetsDD_country={sigla}",
                       nome, sigla)
    print(f"   → {len(out)} offerte trovate")
    return out

def scrape_kpmg_belgio():
    print("🔍 KPMG Belgio (ema-careers.kpmg.com)...")
    out = _sf_classico("https://ema-careers.kpmg.com", "/search/?q=&locationsearch=Belgium",
                       "KPMG Belgio", "BE")
    print(f"   → {len(out)} offerte trovate")
    return out

# ============================================================
# 🏢  SuccessFactors "Career Site Builder" (nuova interfaccia, API JSON)
#
#  KPMG Lussemburgo (careers.kpmg.lu) e Deloitte Lussemburgo (jobs.deloitte.lu):
#  la pagina carica le offerte con POST /services/recruiting/v1/jobs.
#  Se le chiamate dirette non restituiscono nulla (il sito vuole i cookie e
#  il token della sessione del browser) si ripetono dentro Playwright.
# ============================================================

# NOTA (ottobre 2026): senza ordinamento ("sortBy": "") il sito restituisce le
# offerte in un ordine diverso a ogni pagina: le pagine si sovrappongono e una
# parte delle offerte non compare mai (Deloitte 69/79, KPMG 45/55). Con
# l'ordinamento per data l'elenco è completo e stabile (79/79).
SF_CSB_ORDINE = "date"
# Offerte con la stessa data possono ancora scambiarsi di posto tra due pagine:
# si ripete la raccolta (unendo i risultati) finché non si arriva al totale.
SF_CSB_GIRI = 3

def _sf_csb_corpo(pagina, categoria, locale):
    return {"locale": locale, "pageNumber": pagina, "sortBy": SF_CSB_ORDINE, "keywords": "", "location": "",
            "facetFilters": {}, "brand": "", "skills": [], "categoryId": categoria,
            "alertId": "", "rcmCandidateId": ""}

def _sf_csb_requests(host, categoria, locale, pagina_ricerca):
    s = requests.Session()
    s.headers.update(HEADERS)
    r = s.get(host + pagina_ricerca, timeout=30)
    token = re.search(r'csrf[_-]?token["\']?\s*[:=]\s*["\']([^"\']+)', r.text, re.I)
    h = {"Content-Type": "application/json", "Accept": "application/json",
         "Origin": host, "Referer": host + pagina_ricerca}
    if token:
        h["X-CSRF-Token"] = token.group(1)
    # NOTA (ottobre 2026): le pagine si sovrappongono (la stessa offerta torna in
    # pagine diverse), quindi si conta per ID e ci si ferma solo dopo pagine
    # che non portano nulla di nuovo.
    risultati, ids, totale = [], set(), None
    for _giro in range(SF_CSB_GIRI):
        a_vuoto = 0
        for pagina in range(MAX_PAGINE):
            d = s.post(host + "/services/recruiting/v1/jobs", json=_sf_csb_corpo(pagina, categoria, locale),
                       headers=h, timeout=60).json()
            totale = d.get("totalJobs") if totale is None else totale
            blocco = [x.get("response") or {} for x in d.get("jobSearchResult") or []]
            if not blocco:
                break
            nuovi = [j for j in blocco if j.get("id") not in ids]
            ids.update(j.get("id") for j in nuovi)
            risultati += nuovi
            a_vuoto = 0 if nuovi else a_vuoto + 1
            if (totale and len(ids) >= totale) or a_vuoto >= 3:
                break
            time.sleep(0.4)
        if not risultati or not totale or len(ids) >= totale:
            break
    return risultati, totale

def _sf_csb_playwright(host, categoria, locale, pagina_ricerca):
    if not PLAYWRIGHT_OK:
        return [], None
    JS = """async ([categoria, locale, ordine]) => {
        let out = [], totale = null, ids = new Set(), aVuoto = 0;
        for (let pagina = 0; pagina < 100; pagina++) {
            const r = await fetch('/services/recruiting/v1/jobs', {method: 'POST',
                headers: {'Content-Type': 'application/json', 'Accept': 'application/json'},
                body: JSON.stringify({locale, pageNumber: pagina, sortBy: ordine, keywords: '', location: '',
                    facetFilters: {}, brand: '', skills: [], categoryId: categoria, alertId: '', rcmCandidateId: ''})});
            if (!r.ok) break;
            const d = await r.json();
            if (totale === null) totale = d.totalJobs;
            const blocco = (d.jobSearchResult || []).map(x => x.response || {});
            if (!blocco.length) break;
            const nuovi = blocco.filter(j => !ids.has(j.id));
            nuovi.forEach(j => ids.add(j.id));
            out.push(...nuovi);
            aVuoto = nuovi.length ? 0 : aVuoto + 1;
            if ((totale && ids.size >= totale) || aVuoto >= 3) break;
        }
        return {out, totale};
    }"""
    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True, args=["--no-sandbox", "--disable-dev-shm-usage"])
            page = browser.new_context(user_agent=HEADERS["User-Agent"], locale="en-GB").new_page()
            page.goto(host + pagina_ricerca, wait_until="networkidle", timeout=60_000)
            res = page.evaluate(JS, [categoria, locale, SF_CSB_ORDINE])
            browser.close()
            return res.get("out") or [], res.get("totale")
    except Exception as e:
        print(f"    ⚠️  Playwright {host}: {e}")
        return [], None

def _sf_csb(host, nome, categoria=0, locale="en_GB", pagina_ricerca="/search/?q="):
    try:
        jobs, totale = _sf_csb_requests(host, categoria, locale, pagina_ricerca)
    except Exception as e:
        print(f"    ⚠️  {nome}: API → {e}")
        jobs, totale = [], None
    if not jobs:
        print("    → API senza risultati, riprovo dal browser...")
        jobs, totale = _sf_csb_playwright(host, categoria, locale, pagina_ricerca)
    out, visti = [], set()
    for j in jobs:
        jid = j.get("id")
        if not jid or jid in visti:
            continue
        visti.add(jid)
        titolo = html_lib.unescape(j.get("unifiedStandardTitle") or "N/D")
        luoghi = j.get("jobLocationShort") or []
        citta  = (luoghi[0].split(",")[0].strip() if luoghi else "")
        out.append({"titolo":   titolo,
                    "location": nome + (f" · {citta}" if citta else ""),
                    "url":      f"{host}/job/{html_lib.unescape(j.get('urlTitle') or 'job')}/{jid}-{locale}",
                    "_id_src":  f"{host}/job/{jid}",       # stabile anche se cambia il titolo
                    "data":     j.get("unifiedStandardStart") or ""})   # "16/09/2025"
    registra_copertura(nome, len(out), totale)
    return out

def scrape_kpmg_lussemburgo():
    print("🔍 KPMG Lussemburgo (careers.kpmg.lu)...")
    out = _sf_csb("https://careers.kpmg.lu", "KPMG Lussemburgo")
    print(f"   → {len(out)} offerte trovate")
    return out

def scrape_deloitte_lussemburgo():
    print("🔍 Deloitte Lussemburgo (jobs.deloitte.lu)...")
    # 9826901 = categoria "View all Jobs" del portale
    out = _sf_csb("https://jobs.deloitte.lu", "Deloitte Lussemburgo", categoria=9826901,
                  pagina_ricerca="/go/View-all-Jobs/9826901/")
    print(f"   → {len(out)} offerte trovate")
    return out

# ============================================================
# 🏢  WORKDAY generico (API CXS) — Deloitte Irlanda
# ============================================================

def _workday(host, tenant, site, nome, escludi=None):
    """Tutte le offerte di un career site Workday (20 per pagina).
    escludi: regex sulle sedi da scartare."""
    jobs, totale = _workday_tutte(host, tenant, site, {"appliedFacets": {}, "searchText": ""})
    out, escluse = [], 0
    for j in jobs:
        luogo = j.get("locationsText") or ""
        if escludi and re.search(escludi, luogo, re.I):
            escluse += 1
            continue
        path = j.get("externalPath") or ""
        out.append({"titolo":   j.get("title") or "N/D",
                    "location": nome + (f" · {luogo}" if luogo else ""),
                    "url":      f"https://{host}/en-US/{site}{path}" if path else "",
                    "data":     _workday_data(j.get("postedOn"))})
    if escluse:
        print(f"    → escluse {escluse} offerte fuori dal paese")
    registra_copertura(nome, len(out) + escluse, totale)
    return out

def scrape_deloitte_irlanda():
    print("🔍 Deloitte Irlanda (Workday)...")
    out = []
    for site in ["Experienced_Professionals", "Early_Careers"]:
        # Belfast è Irlanda del Nord (Regno Unito)
        out += _workday("deloitteie.wd3.myworkdayjobs.com", "deloitteie", site, "Deloitte Irlanda",
                        escludi=r"belfast|northern ireland")
    print(f"   → {len(out)} offerte trovate")
    return out

# ============================================================
# 🏢  ACCENTURE ITALIA  —  Workday (requests, API REST diretta)
#
#  Filtro paese: facet "locationCountry", ID Italia fisso.
#  Paginazione: offset crescente di 20 fino al "total" dichiarato.
#
#  NOTA (ottobre 2026): Workday risponde HTTP 429 (rate limit) alle
#  richieste da IP di datacenter, e la run restava rossa con 0 offerte.
#  Ora: header Origin/Referer, retry con backoff sui 429 e, se requests
#  non basta, le stesse chiamate API eseguite dentro un browser Playwright
#  (stesso dominio, cookie reali).
# ============================================================

ACCENTURE_API  = "https://accenture.wd103.myworkdayjobs.com/wday/cxs/accenture/AccentureCareers/jobs"
ACCENTURE_BASE = "https://accenture.wd103.myworkdayjobs.com/en-US/AccentureCareers"

def _accenture_post(body, headers):
    """POST Workday con retry/backoff sui 429, sui 5xx e sugli errori di rete
    (attese più lunghe della sessione generica: il rate limit di Workday è
    severo). Ritorna il JSON o None."""
    # Un 429 blocca le richieste dirette ma di solito non il browser: al primo si
    # passa subito al browser, anche per i paesi successivi. Prima si aspettavano
    # quasi 4 minuti per ognuno dei 4 paesi (26/12/2026: 16 minuti su 26).
    # Senza browser restano le attese crescenti, fino a ~4 minuti in tutto.
    if ACCENTURE_API in _WORKDAY_BLOCCATI:
        return None
    for attesa in (0, 10, 30, 60, 120):
        time.sleep(attesa)
        try:
            r = requests.post(ACCENTURE_API, headers=headers, json=body, timeout=20)
            if r.status_code == 429 and PLAYWRIGHT_OK:
                print("    ⚠️  Accenture HTTP 429: d'ora in poi uso il browser")
                _WORKDAY_BLOCCATI.add(ACCENTURE_API)
                return None
            if r.status_code == 429 or r.status_code >= 500:
                print(f"    ⚠️  Accenture HTTP {r.status_code}, riprovo...")
                continue
            r.raise_for_status()
            return r.json()
        except (requests.ConnectionError, requests.Timeout) as e:
            print(f"    ⚠️  POST Workday Accenture → {e}, riprovo...")
            continue
        except Exception as e:
            print(f"    ⚠️  POST Workday Accenture → {e}")
            return None
    print("    ⚠️  Accenture: errore persistente dopo i retry")
    return None

# ID del facet "locationCountry" di Workday (letti dal facet, ottobre 2026)
ACCENTURE_PAESI = {
    "Italia":      "8cd04a563fd94da7b06857a79faaf815",
    "Belgio":      "a04ea128f43a42e59b1e6a19e8f0b374",
    "Lussemburgo": "328b82f597514643a7683a78fc67c3f1",
    "Irlanda":     "04a05835925f45b3a59406a2a6b72c8a",
    "Paesi Bassi": "9696868b09c64d52a62ee13b052383cc",
}

def _accenture_playwright(ITALIA_ID, LIMIT):
    """Fallback: stesse chiamate API, ma eseguite dentro un browser reale."""
    if not PLAYWRIGHT_OK:
        return []
    JS = """async ([id, limit]) => {
        const url = '/wday/cxs/accenture/AccentureCareers/jobs';
        let out = [], offset = 0, total = null, tentativi = 0;
        while (true) {
            const r = await fetch(url, {method:'POST',
                headers:{'Content-Type':'application/json','Accept':'application/json'},
                body: JSON.stringify({appliedFacets:{locationCountry:[id]},
                                      limit, offset, searchText:''})});
            if (r.status === 429 && tentativi < 4) {        // rate limit: aspetta e riprova
                tentativi++;
                await new Promise(res => setTimeout(res, 30000 * tentativi));
                continue;
            }
            if (!r.ok) return {status: r.status, jobs: out};
            tentativi = 0;
            const d = await r.json();
            if (total === null) total = d.total || 0;
            if (!d.jobPostings || !d.jobPostings.length) break;
            out.push(...d.jobPostings);
            offset += limit;
            if (offset >= total) break;
            await new Promise(res => setTimeout(res, 2500));
        }
        return {status: 200, jobs: out};
    }"""
    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True, args=["--no-sandbox", "--disable-dev-shm-usage"])
            ctx  = browser.new_context(user_agent=HEADERS["User-Agent"], locale="it-IT")
            page = ctx.new_page()
            # Per la fetch basta l'origine della pagina: "networkidle" aspetta anche le risorse
            # di terzi, e sui runner GitHub è andato in timeout (45 s) in tutte le verifiche dal 4/12/2026.
            page.goto(ACCENTURE_BASE, wait_until="domcontentloaded", timeout=60_000)
            res = page.evaluate(JS, [ITALIA_ID, LIMIT])
            browser.close()
            if not isinstance(res, dict):
                return []
            if res.get("status") != 200:
                print(f"    ⚠️  Accenture via browser → HTTP {res.get('status')}")
            return res.get("jobs") or []
    except Exception as e:
        print(f"    ⚠️  Playwright Accenture error: {e}")
        return []

def scrape_accenture(paese="Italia"):
    print(f"🔍 Accenture {paese} (Workday)...")
    ITALIA_ID = ACCENTURE_PAESI[paese]      # (nome storico: è l'ID del paese richiesto)
    LIMIT = 20
    headers = {**HEADERS, "Content-Type": "application/json", "Accept": "application/json",
               "Origin": "https://accenture.wd103.myworkdayjobs.com",
               "Referer": ACCENTURE_BASE}

    jobs, offset, totale = [], 0, None
    for _ in range(MAX_PAGINE):
        dati = _accenture_post({"appliedFacets": {"locationCountry": [ITALIA_ID]},
                                "limit": LIMIT, "offset": offset, "searchText": ""}, headers)
        if dati is None:
            break
        if totale is None:
            totale = dati.get("total") or 0
        page_jobs = dati.get("jobPostings") or []
        if not page_jobs:
            break
        jobs.extend(page_jobs)
        offset += LIMIT
        if offset >= totale:
            break
        time.sleep(2.5)   # Workday limita le richieste ravvicinate (HTTP 429)

    # Anche una raccolta interrotta a metà (es. 429 dopo qualche pagina) passa
    # dal browser: le offerte saltate tornerebbero domani come false "nuove".
    if not jobs or (totale and len(jobs) < totale):
        if jobs:
            print(f"    → raccolte {len(jobs)} su {totale} via requests, riprovo dal browser...")
        else:
            print("    → requests senza risultati, provo dal browser (Playwright)...")
        jobs_pw = _accenture_playwright(ITALIA_ID, LIMIT)
        if len(jobs_pw) > len(jobs):
            jobs = jobs_pw

    risultati, visti = [], set()
    for j in jobs:
        path = j.get("externalPath", "")
        if path in visti:
            continue
        visti.add(path)
        bullet = j.get("bulletFields", [])
        luogo  = bullet[1] if len(bullet) > 1 else ""
        risultati.append({
            "titolo":   j.get("title") or "N/D",
            "location": f"Accenture {paese}" + (f" · {luogo}" if luogo and luogo != "Location Negotiable" else ""),
            "url":      f"{ACCENTURE_BASE}{path}" if path else "",
            "data":     _workday_data(j.get("postedOn")),
        })

    # Il totale di Workday conta le righe, e la stessa offerta può comparire in
    # più righe (ottobre 2026: 176 righe = 173 offerte, sempre le stesse 3
    # ripetute anche cercando per categoria). La copertura confronta righe con
    # righe; le offerte inviate restano senza doppioni.
    registra_copertura(f"Accenture {paese}", len(jobs), totale)
    if len(risultati) < len(jobs):
        print(f"    → {len(jobs) - len(risultati)} righe ripetute (stessa offerta): "
              f"{len(risultati)} offerte diverse")
    print(f"   → {len(risultati)} offerte trovate")
    return risultati

# ============================================================
# 🏢  NTT DATA ITALIA  —  requests + paginazione HTML classica
#
#  Paginazione: /career/posizioni-aperte/page/N. Selettore: a.job-detail-link.
# ============================================================

def scrape_nttdata():
    print("🔍 NTT DATA Italia...")
    BASE = "https://it.nttdata.com/career/posizioni-aperte"
    risultati = []
    visti = set()

    for page in range(1, MAX_PAGINE + 1):
        url = f"{BASE}/page/{page}" if page > 1 else BASE
        r = http_get(url)
        if not r:
            break
        soup  = BeautifulSoup(r.text, "lxml")
        cards = soup.select("a.job-detail-link")
        if not cards:
            break
        nuovi = 0
        for a in cards:
            titolo_el = a.select_one(".is-h5")
            loc_el    = a.select_one(".is-small")
            href      = a.get("href", "")
            if href and not href.startswith("http"):
                href = "https://it.nttdata.com" + href
            if href in visti:
                continue
            visti.add(href)
            nuovi += 1
            risultati.append({
                "titolo":   titolo_el.get_text(strip=True) if titolo_el else "N/D",
                "location": f"NTT DATA Italia · {loc_el.get_text(strip=True)}" if loc_el else "NTT DATA Italia",
                "url":      href,
                "data":     "",
            })
        if nuovi == 0:          # pagina ripetuta (oltre la fine) → stop
            break
        time.sleep(0.3)

    # NOTA (ottobre 2026): it.nttdata.com mostra solo la consulenza. Le offerte
    # italiane delle infrastrutture (ex NTT Ltd, es. Milano/Segrate) sono solo
    # sul portale globale: si aggiungono quelle che non sono già nell'elenco
    # (confronto per ID Salesforce). Se il portale non risponde si tiene
    # comunque l'elenco di it.nttdata.com.
    gia = {_nttdata_salesforce_id(o["url"]) for o in risultati} - {None}
    phenom, _ = _nttdata_phenom("Italy")
    extra = [_nttdata_offerta(j, "Italia") for j in phenom
             if _nttdata_salesforce_id(j.get("applyUrl")) not in gia]
    if extra:
        print(f"    → +{len(extra)} dal portale globale NTT DATA (non presenti su it.nttdata.com)")
    risultati += extra

    print(f"   → {len(risultati)} offerte trovate")
    return risultati

# ============================================================
# 🏢  NTT DATA  —  portale globale careers.nttdata.com (Phenom)
#
#  NOTA (ottobre 2026): NTT DATA pubblica le offerte su due sistemi:
#  - la consulenza (ex everis) su Salesforce, careers.emeal.nttdata.com;
#    per l'Italia le stesse offerte sono su it.nttdata.com;
#  - le infrastrutture (ex NTT Ltd) su Workday, nttlimited.wd3.myworkdayjobs.com.
#  Il portale globale Phenom le raccoglie entrambe e si filtra per paese
#  (stesso endpoint POST /widgets di PwC Italia). Il Belgio (22 offerte)
#  non ha un elenco sul sito nazionale: si legge solo da qui.
# ============================================================

NTT_PHENOM = "https://careers.nttdata.com"
# Nomi di città come li scrive Phenom (spesso in spagnolo) → nome locale
NTT_CITTA = {"bruselas": "Bruxelles", "brussels": "Bruxelles", "milán": "Milano", "milan": "Milano",
             "roma": "Roma", "rome": "Roma", "turín": "Torino", "turin": "Torino", "nápoles": "Napoli"}

def _nttdata_phenom(paese):
    """Tutte le offerte del portale globale NTT DATA per un paese ("Belgium",
    "Italy"). Ritorna (lista di job Phenom, totale dichiarato) o ([], None)."""
    jobs, totale, visti = [], None, set()
    for _ in range(10):
        body = {"lang": "en_global", "deviceType": "desktop", "country": "global",
                "pageName": "search-results", "ddoKey": "refineSearch", "sortBy": "",
                "subsearch": "", "from": len(jobs), "jobs": True, "counts": True,
                "all_fields": ["category", "country", "state", "city", "type"],
                "size": 200, "clearAll": False, "jdsource": "facets", "isSliderEnable": False,
                "pageId": "page20", "siteType": "external", "keywords": "", "global": True,
                "selected_fields": {"country": [paese]}, "locationData": {}}
        d = _json(http_post(f"{NTT_PHENOM}/widgets", json=body, timeout=30,
                            headers={"Content-Type": "application/json", "Accept": "application/json"}))
        try:
            rs = d["refineSearch"]
            pagina = rs["data"]["jobs"] or []
        except (TypeError, KeyError):
            print(f"    ⚠️  Phenom NTT DATA ({paese}): risposta assente o inattesa")
            break
        if totale is None:
            totale = rs.get("totalHits")
        nuovi = [j for j in pagina if j.get("jobId") not in visti]
        visti.update(j.get("jobId") for j in nuovi)
        jobs.extend(nuovi)
        if not nuovi or (totale and len(jobs) >= totale):
            break
    return jobs, totale

def _nttdata_salesforce_id(url):
    """ID Salesforce dell'offerta (minuscolo), da careers.emeal.nttdata.com/s/offer/<ID>/…
    o da it.nttdata.com/jobs/<id>-slug: serve a non contare due volte la stessa offerta."""
    m = re.search(r"/s/offer/([A-Za-z0-9]{15,18})/", url or "") or \
        re.search(r"/jobs/([a-z0-9]{15,18})-", url or "", re.I)
    return m.group(1).lower() if m else None

# Nome del paese per il portale Phenom (filtro "country")
NTT_PAESI = {"Italia": "Italy", "Belgio": "Belgium", "Lussemburgo": "Luxembourg",
             "Irlanda": "Ireland", "Paesi Bassi": "Netherlands"}

def _nttdata_offerta(j, paese_it):
    link = j.get("applyUrl") or ""
    link = re.sub(r"\?utm_[^#]*$", "", link)        # careers.emeal: toglie ?utm_medium=…
    if _ntt_link_anteprima(link) or not link:
        link = _ntt_pagina_phenom(j)
    citta = (j.get("city") or "").strip()
    citta = NTT_CITTA.get(citta.lower(), citta)
    # Offerta multi-sede la cui sede principale è in un altro paese (es. Milano
    # nella ricerca "Belgium"): la città indicata sarebbe fuorviante
    if j.get("country") and j.get("country") != NTT_PAESI.get(paese_it):
        citta = ""
    return {"titolo":   j.get("title") or "N/D",
            "location": f"NTT DATA {paese_it}" + (f" · {citta}" if citta else ""),
            "url":      _senza_apply(link),                    # Workday: pagina dell'offerta
            "_id_src":  f"ntt-phenom:{j.get('jobId')}",        # stabile anche se cambia il link
            "data":     (j.get("postedDate") or "")[:10]}

def _ntt_link_anteprima(link):
    """Link di candidatura verso l'ambiente di anteprima SAP (career8preview.sapsf.com,
    company=NTTDTEST2). NOTA (ottobre 2026): non sono offerte di prova. Sono le
    offerte vere della consulenza NTT DATA Irlanda (10 su 16, es. "Lead Business
    Analyst - Lending"), pubblicate sul portale con un link di candidatura
    sbagliato. La loro pagina pubblica su careers.nttdata.com funziona."""
    return bool(re.search(r"preview\.sapsf|[?&]company=\w*test", link or "", re.I))

def _ntt_pagina_phenom(j):
    """Pagina pubblica dell'offerta sul portale globale NTT DATA."""
    slug = re.sub(r"[^A-Za-z0-9]+", "-", j.get("title") or "").strip("-") or "job"
    return f"{NTT_PHENOM}/global/en/job/{j.get('jobId')}/{slug}"

def scrape_nttdata_paese(paese):
    """NTT DATA fuori dall'Italia: solo dal portale globale Phenom."""
    print(f"🔍 NTT DATA {paese} (portale globale Phenom)...")
    jobs, totale = _nttdata_phenom(NTT_PAESI[paese])
    risultati = [_nttdata_offerta(j, paese) for j in jobs]
    registra_copertura(f"NTT DATA {paese}", len(risultati), totale)
    print(f"   → {len(risultati)} offerte trovate")
    return risultati

def scrape_nttdata_belgio():
    return scrape_nttdata_paese("Belgio")

# ============================================================
# 🏢  BIP  —  Oracle Recruiting Cloud (requests, API REST diretta)
#
#  Ogni offerta include PrimaryLocationCountry: filtro Italia affidabile.
#  Paginazione: offset crescente di 25, fino al TotalJobsCount.
# ============================================================

def scrape_bip():
    print("🔍 Bip (Oracle Recruiting Cloud)...")
    BASE = "https://fa-etjb-saasfaprod1.fa.ocs.oraclecloud.com"
    API  = f"{BASE}/hcmRestApi/resources/latest/recruitingCEJobRequisitions"
    LIMIT = 25
    risultati = []

    headers = {**HEADERS, "Accept": "application/json"}
    offset = 0
    totale_dichiarato = None
    visti = set()
    for _ in range(MAX_PAGINE):
        finder = (f"findReqs;siteNumber=CX_1,limit={LIMIT},offset={offset},"
                  f"sortBy=POSTING_DATES_DESC")
        params = {"onlyData": "true", "expand": "requisitionList", "finder": finder}
        j_resp = _json(http_get(API, headers=headers, params=params))
        try:
            dati = j_resp["items"][0]
        except (TypeError, KeyError, IndexError):
            print("    ⚠️  Oracle Bip: risposta assente o inattesa")
            break

        if totale_dichiarato is None:
            totale_dichiarato = dati.get("TotalJobsCount") or 0

        reqs = dati.get("requisitionList") or []
        if not reqs:
            break
        for j in reqs:
            if j.get("PrimaryLocationCountry") != "IT":
                continue
            job_id = j.get("Id", "")
            if job_id and job_id in visti:
                continue
            visti.add(job_id)
            risultati.append({
                "titolo":   j.get("Title") or "N/D",
                "location": "Bip Italia",
                "url":      f"{BASE}/hcmUI/CandidateExperience/en/sites/CX_1/job/{job_id}" if job_id else "",
                "data":     j.get("PostedDate", ""),
            })

        offset += LIMIT
        # Senza totale dichiarato si va avanti finché arrivano pagine piene
        if (totale_dichiarato and offset >= totale_dichiarato) or len(reqs) < LIMIT:
            break
        time.sleep(0.2)

    print(f"   → {len(risultati)} offerte trovate")
    return risultati

# ============================================================
# 🏢  DIGITAL360 (Digital360, P4I, FPA, Digital360 GOV, Cryptonet Labs)
#
#  Sito HubSpot server-side. Paginazione: ?page=N.
#  ATTENZIONE: alcuni annunci (stesso ruolo, sedi diverse) condividono
#  LO STESSO URL — si aggiunge la città come frammento (#città) per
#  rendere l'hash univoco per sede.
# ============================================================

def scrape_digital360():
    print("🔍 Digital360 (gruppo: Digital360, P4I, FPA, GOV, Cryptonet Labs)...")
    BASE = "https://www.digital360.it/posizioni-aperte"
    risultati = []
    visti = set()

    for page in range(1, MAX_PAGINE + 1):
        r = http_get(BASE, params={"page": page})
        if not r:
            break
        soup  = BeautifulSoup(r.text, "lxml")
        cards = soup.select("div.positions-item")
        if not cards:
            break
        nuovi = 0
        for c in cards:
            tag_el = c.select(".item-pre-heading p")
            azienda  = tag_el[0].get_text(strip=True) if len(tag_el) > 0 else "Digital360"
            citta    = tag_el[1].get_text(strip=True) if len(tag_el) > 1 else ""
            modalita = tag_el[2].get_text(strip=True) if len(tag_el) > 2 else ""
            h3 = c.select_one("h3.item-heading")
            a  = c.select_one(".item-actions a")
            href = a.get("href", "") if a else ""
            if href and citta:
                href = f"{href}#{citta.lower().replace(' ', '-')}"
            titolo = h3.get_text(strip=True) if h3 else "N/D"
            chiave = href or f"{titolo}|{citta}"
            if chiave in visti:
                continue
            visti.add(chiave)
            nuovi += 1
            risultati.append({
                "titolo":   titolo,
                "location": f"{azienda} · {citta}" + (f" ({modalita})" if modalita else ""),
                "url":      href,
                "data":     "",
            })
        if nuovi == 0:          # pagina ripetuta (oltre la fine) → stop
            break
        time.sleep(0.3)

    print(f"   → {len(risultati)} offerte trovate")
    return risultati

# ============================================================
# 🏢  CAPGEMINI  —  SAP SuccessFactors (careers.capgemini.com)
#
#  Fino al 20/12/2026 si usava l'API cg-jobstream-api.azurewebsites.net,
#  che ora risponde "403 Ip Forbidden" (o va in timeout) agli IP dei
#  datacenter, GitHub Actions compreso. Le offerte sono le stesse del
#  portale SuccessFactors, letto con _sf_classico.
#
#  ATTENZIONE: la ricerca filtra per LINGUA dell'annuncio (locale), non solo
#  per paese. Con il solo locale di default (en_US) l'Italia mostra 66
#  offerte su ~195: le altre sono pubblicate in en_GB (la maggior parte) o
#  in italiano. Si sommano quindi le ricerche di più locale, togliendo i
#  doppioni. I locale non attivi sul portale (es. nl_BE) ricadono su en_US.
#
#  Gli ID in seen_jobs.json erano calcolati sull'URL dell'API, che è la
#  pagina dell'offerta + CAPGEMINI_SUFFISSO: lo si aggiunge anche qui,
#  così le offerte già viste non tornano tutte "nuove".
# ============================================================

CAPGEMINI_PAESI   = {"Italia": "IT", "Belgio": "BE", "Lussemburgo": "LU",
                     "Irlanda": "IE", "Paesi Bassi": "NL"}
CAPGEMINI_LOCALE  = ("en_GB", "en_US", "it_IT", "fr_FR", "nl_NL", "de_DE")
CAPGEMINI_SUFFISSO = "?feedId=388633&utm_source=CareerSite"

def scrape_capgemini(paese="Italia"):
    nome = f"Capgemini {paese}"
    print(f"🔍 {nome} (careers.capgemini.com)...")
    sigla = CAPGEMINI_PAESI[paese]
    risultati, visti, totale = [], set(), 0
    for loc in CAPGEMINI_LOCALE:
        totali = []
        trovate = _sf_classico("https://careers.capgemini.com",
                               f"/search/?q=&locale={loc}&optionsFacetsDD_country={sigla}",
                               nome, totali=totali)
        nuove = [o for o in trovate if o["url"].split("?")[0] not in visti]
        # Un locale non attivo sul portale ricade su en_US e ne ripete le
        # offerte: il suo totale non va sommato.
        if trovate and not nuove:
            continue
        totale += (totali[0][0] or 0) if totali else 0
        for o in nuove:
            url = o["url"].split("?")[0]
            if url in visti:
                continue
            visti.add(url)
            o["url"] = url + CAPGEMINI_SUFFISSO
            risultati.append(o)
    registra_copertura(nome, len(risultati), totale or None)
    print(f"   → {len(risultati)} offerte trovate")
    return risultati

# ============================================================
# 🏢  ALTRE SOCIETÀ DI CONSULENZA (aggiunte a ottobre 2026)
#
#  Roland Berger, Simon-Kucher, Gartner, Oliver Wyman, Grant Thornton.
#  Molte pubblicano un unico elenco mondiale: lo si scarica una volta per
#  run (_una_volta) e lo si filtra per paese (_nel_paese).
#
#  Valutate a ottobre 2026 e NON incluse:
#  - Arthur D. Little: il portale iCIMS chiede una verifica "sei umano?"
#    (AWS WAF) anche al browser automatico;
#  - IBM Consulting: la ricerca di ibm.com/careers mostra ~4 offerte per
#    paese e nessuna dell'area Consulting;
#  - ZS (API jobs.zs.com), L.E.K. (lek.tal.net), OC&C (careers.occstrategy.com):
#    nessuna offerta in Italia, Belgio, Lussemburgo, Irlanda o Paesi Bassi;
#  - Grant Thornton Italia, Lussemburgo, Paesi Bassi: nessun elenco di offerte
#    trovato sui siti ufficiali.
# ============================================================

_CACHE_ELENCHI = {}

def _una_volta(chiave, fn):
    """Scarica un elenco mondiale una sola volta per run, anche se più fonti
    (una per paese) lo usano. Gli errori non vengono memorizzati."""
    if chiave not in _CACHE_ELENCHI:
        _CACHE_ELENCHI[chiave] = fn()
    return _CACHE_ELENCHI[chiave]

PAESI_RE = {
    "Italia": re.compile(r"\b(italy|italia|milan|milano|rome|roma|turin|torino|bologna|naples|napoli|"
                         r"padova|padua|florence|firenze|genova|genoa|segrate|verona|bari)\b", re.I),
    "Belgio": re.compile(r"\b(belgium|belgique|belgi[eë]|brussels|bruxelles|brussel|antwerp|antwerpen|"
                         r"ghent|gent|li[eè]ge|diegem|zaventem|machelen|mechelen|leuven|hasselt|namur|"
                         r"charleroi|jumet|tournai|kortrijk)\b", re.I),
    "Lussemburgo": re.compile(r"\b(luxembourg|luxemburg|kirchberg|bertrange|leudelange|belvaux)\b", re.I),
    "Irlanda": re.compile(r"\b(ireland|dublin|cork|limerick|galway|waterford)\b", re.I),
    "Paesi Bassi": re.compile(r"\b(netherlands|nederland|holland|amsterdam|rotterdam|utrecht|eindhoven|"
                              r"the hague|den haag|amstelveen|groningen|zwolle|arnhem|amersfoort|"
                              r"'s-hertogenbosch|den bosch|maastricht)\b", re.I),
}
PAESI_CODICI = {"Italia": {"IT", "ITA"}, "Belgio": {"BE", "BEL"}, "Lussemburgo": {"LU", "LUX"},
                "Irlanda": {"IE", "IRL"}, "Paesi Bassi": {"NL", "NLD"}}

def _nel_paese(paese, testo="", codici=()):
    """L'offerta è (anche) in quel paese? Per codice ISO o per nome di città/paese.
    Belfast / Irlanda del Nord non contano come Irlanda."""
    if any((c or "").upper() in PAESI_CODICI[paese] for c in codici):
        return True
    t = testo or ""
    if paese == "Irlanda":
        t = re.sub(r"northern ireland", " ", t, flags=re.I)
    return bool(PAESI_RE[paese].search(t))

def _offerta(nome, titolo, url, luogo="", data="", id_src=None):
    o = {"titolo":   html_lib.unescape((titolo or "N/D").strip()),
         "location": nome + (f" · {luogo.strip()}" if luogo and luogo.strip() else ""),
         "url":      url or "",
         "data":     data or ""}
    if id_src:
        o["_id_src"] = id_src
    return o

def _citta_del_paese(paese, testo):
    """Dalla lista di sedi tiene quelle del paese ("Milan; Paris" → "Milan")."""
    parti = [p.strip() for p in re.split(r"[;|/]|\s{2,}", testo or "") if p.strip()]
    utili = [p for p in parti if _nel_paese(paese, p)]
    return ", ".join(dict.fromkeys(utili))[:80] if utili else ""

# ---------- Roland Berger (ricerca del sito, link a SmartRecruiters) ----------
def _rb_tutte():
    api = "https://rolandberger-search-api.e-spirit.cloud/v1/prepared_search/JoinJobs/execute/"
    out, visti, totale = [], set(), None
    for pagina in range(1, 30):
        d = _json(http_get(api, params={"language": "en", "query": "*", "page": pagina, "rows": 100}))
        if not isinstance(d, dict):
            break
        totale = totale or d.get("numRows")
        nuovi = [r for r in d.get("results") or [] if r.get("id") not in visti]
        if not nuovi:
            break
        visti.update(r.get("id") for r in nuovi)
        out += nuovi
        if totale and len(out) >= totale:
            break
    return out, totale

def scrape_roland_berger(paese):
    nome = f"Roland Berger {paese}"
    print(f"🔍 {nome} (rolandberger.com)...")
    jobs, _ = _una_volta("rolandberger", _rb_tutte)
    out = []
    for j in jobs:
        luoghi = "; ".join(j.get("location") or [])
        if not _nel_paese(paese, luoghi):
            continue
        titolo = (j.get("title") or j.get("positionProfile___alternativejobtitle") or ["N/D"])[0]
        out.append(_offerta(nome, titolo, j.get("link") or "", _citta_del_paese(paese, luoghi),
                            id_src=f"rolandberger:{j.get('id')}"))
    print(f"   → {len(out)} offerte trovate")
    return out

# ---------- Oliver Wyman (Phenom di Marsh McLennan) ----------
def _phenom_generico(host, paese_en, extra, size=200):
    jobs, totale, visti = [], None, set()
    for _ in range(10):
        body = {"lang": "en_global", "deviceType": "desktop", "country": "global",
                "ddoKey": "refineSearch", "sortBy": "", "subsearch": "", "from": len(jobs),
                "jobs": True, "counts": True, "all_fields": ["category", "country", "state", "city", "type"],
                "size": size, "clearAll": False, "jdsource": "facets", "isSliderEnable": False,
                "siteType": "external", "keywords": "", "global": True,
                "selected_fields": {"country": [paese_en]}, "locationData": {}, **extra}
        d = _json(http_post(f"{host}/widgets", json=body, timeout=30,
                            headers={"Content-Type": "application/json", "Accept": "application/json",
                                     "Origin": host, "Referer": f"{host}/global/en/"}))
        try:
            rs = d["refineSearch"]
            pagina = rs["data"]["jobs"] or []
        except (TypeError, KeyError):
            break
        totale = totale if totale is not None else rs.get("totalHits")
        nuovi = [j for j in pagina if j.get("jobId") not in visti]
        visti.update(j.get("jobId") for j in nuovi)
        jobs += nuovi
        if not nuovi or (totale and len(jobs) >= totale):
            break
    return jobs, totale

def scrape_oliver_wyman(paese):
    nome = f"Oliver Wyman {paese}"
    print(f"🔍 {nome} (careers.marsh.com)...")
    jobs, totale = _phenom_generico("https://careers.marsh.com", NTT_PAESI[paese],
                                    {"refNum": "MAMCGLOBAL", "pageName": "Oliver Wyman Search",
                                     "pageId": "page52-prod-ds", "rk": "l-oliver-wyman-search"})
    # Il portale (e il Workday) di Marsh McLennan non ha un filtro per società:
    # le offerte di Oliver Wyman hanno il marchio nel titolo ("Oliver Wyman - …"),
    # le altre sono di Marsh, Mercer o Guy Carpenter.
    jobs = [j for j in jobs if re.search(r"oliver\s*wyman", j.get("title") or "", re.I)]
    out = []
    for j in jobs:
        link = j.get("applyUrl") or ""
        url = (f"https://careers.marsh.com/global/en/job/{j.get('jobId')}" if j.get("jobId") else _senza_apply(link))
        out.append(_offerta(nome, j.get("title"), url, j.get("city") or "", (j.get("postedDate") or "")[:10],
                            id_src=f"marsh:{j.get('jobId')}"))
    print(f"   → {len(out)} offerte trovate")
    return out

# ---------- Grant Thornton Belgio (Recruitee) ----------
def scrape_grant_thornton_belgio():
    print("🔍 Grant Thornton Belgio (careers.grantthornton.be)...")
    d = _json(http_get("https://careers.grantthornton.be/api/offers/"))
    out = []
    for o in (d or {}).get("offers") or []:
        out.append(_offerta("Grant Thornton Belgio", o.get("title"), o.get("careers_url") or o.get("url"),
                            o.get("city") or "", (o.get("published_at") or o.get("created_at") or "")[:10],
                            id_src=f"recruitee:{o.get('id')}"))
    print(f"   → {len(out)} offerte trovate")
    return out

# ---------- Grant Thornton Irlanda (Oracle Recruiting Cloud) ----------
def _oracle_orc(base, sito, nome, codice_paese):
    api = f"{base}/hcmRestApi/resources/latest/recruitingCEJobRequisitions"
    out, offset, totale, visti = [], 0, None, set()
    for _ in range(MAX_PAGINE):
        d = _json(http_get(api, headers={"Accept": "application/json"}, params={
            "onlyData": "true", "expand": "requisitionList",
            "finder": f"findReqs;siteNumber={sito},limit=25,offset={offset},sortBy=POSTING_DATES_DESC"}))
        try:
            dati = d["items"][0]
        except (TypeError, KeyError, IndexError):
            break
        totale = totale or dati.get("TotalJobsCount")
        reqs = dati.get("requisitionList") or []
        if not reqs:
            break
        for j in reqs:
            if j.get("PrimaryLocationCountry") != codice_paese or j.get("Id") in visti:
                continue
            visti.add(j.get("Id"))
            out.append(_offerta(nome, j.get("Title"),
                                f"{base}/hcmUI/CandidateExperience/en/sites/{sito}/job/{j.get('Id')}",
                                (j.get("PrimaryLocation") or "").split(",")[0], j.get("PostedDate") or ""))
        offset += 25
        if (totale and offset >= totale) or len(reqs) < 25:
            break
        time.sleep(0.2)
    return out

def scrape_grant_thornton_irlanda():
    print("🔍 Grant Thornton Irlanda (Oracle)...")
    out = _oracle_orc("https://ehzq.fa.us2.oraclecloud.com", "GrantThorntonIrelandExperiencedHires",
                      "Grant Thornton Irlanda", "IE")
    print(f"   → {len(out)} offerte trovate")
    return out

# ---------- Simon-Kucher (Cornerstone OnDemand) ----------
SK_SITO = "https://simon-kucher.csod.com/ux/ats/careersite/6/home?c=simon-kucher"

def _sk_token():
    """Token pubblico del career site (lo usa la pagina per l'API di ricerca)."""
    r = http_get(SK_SITO)
    m = re.search(r'"token"\s*:\s*"([^"]+)"', r.text) if r else None
    if m:
        return m.group(1)
    if not PLAYWRIGHT_OK:
        return None
    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True, args=["--no-sandbox", "--disable-dev-shm-usage"])
            page = browser.new_page(user_agent=HEADERS["User-Agent"])
            token = {}
            page.on("request", lambda req: token.setdefault("v", req.headers.get("authorization"))
                    if "rec-job-search" in req.url else None)
            page.goto(SK_SITO, wait_until="networkidle", timeout=60_000)
            browser.close()
            v = token.get("v") or ""
            return v.replace("Bearer ", "") or None
    except Exception as e:
        print(f"    ⚠️  Simon-Kucher token: {e}")
        return None

def _sk_tutte():
    token = _sk_token()
    if not token:
        print("    ⚠️  Simon-Kucher: token del career site non trovato")
        return []
    out, totale = [], None
    for pagina in range(1, 40):
        body = {"careerSiteId": 6, "careerSitePageId": 6, "pageNumber": pagina, "pageSize": 100,
                "cultureId": 1, "searchText": "", "cultureName": "en-US", "states": [],
                "countryCodes": ["it", "be", "lu", "ie", "nl"], "cities": [], "placeID": "",
                "radius": None, "postingsWithinDays": None, "customFieldCheckboxKeys": [],
                "customFieldDropdowns": [], "customFieldRadios": []}
        d = _json(http_post("https://eu-fra.api.csod.com/rec-job-search/external/jobs", json=body,
                            headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"}))
        dati = (d or {}).get("data") or {}
        totale = totale or dati.get("totalCount")
        blocco = dati.get("requisitions") or []
        if not blocco:
            break
        out += blocco
        if totale and len(out) >= totale:
            break
    return out

def _data_usa(testo):
    """Cornerstone dà le date come mese/giorno/anno ("7/1/2025" = 1 luglio):
    si convertono in AAAA-MM-GG, altrimenti verrebbero lette come giorno/mese."""
    m = re.match(r"(\d{1,2})/(\d{1,2})/(\d{4})", (testo or "").strip())
    return f"{m.group(3)}-{int(m.group(1)):02d}-{int(m.group(2)):02d}" if m else ""

def scrape_simon_kucher(paese):
    nome = f"Simon-Kucher {paese}"
    print(f"🔍 {nome} (Cornerstone)...")
    out = []
    for j in _una_volta("simonkucher", _sk_tutte):
        luoghi = j.get("locations") or []
        if not any(_nel_paese(paese, l.get("city") or "", [l.get("country")]) for l in luoghi):
            continue
        citta = ", ".join(l.get("city") for l in luoghi if l.get("city") and _nel_paese(paese, "", [l.get("country")]))
        rid = j.get("requisitionId")
        out.append(_offerta(nome, j.get("displayJobTitle"),
                            f"https://simon-kucher.csod.com/ux/ats/careersite/6/home/requisition/{rid}?c=simon-kucher",
                            citta, _data_usa(j.get("postingEffectiveDate")), id_src=f"csod-sk:{rid}"))
    print(f"   → {len(out)} offerte trovate")
    return out

# ---------- Gartner (jobs.gartner.com, filtro per paese del sito) ----------
GARTNER_PAESI = {"Italia": ["Italy", "Remote - Italy"], "Belgio": ["Belgium", "Remote - Belgium"],
                 "Irlanda": ["Ireland", "Remote - Ireland"], "Paesi Bassi": ["Netherlands", "Remote - Netherlands"]}

def scrape_gartner(paese):
    """Il feed RSS non indica la sede e l'elenco senza filtri si ferma a 400
    offerte: si usa il filtro "country" del sito (anche "Remote - <paese>")."""
    nome = f"Gartner {paese}"
    print(f"🔍 {nome} (jobs.gartner.com)...")
    out, visti = [], set()
    for valore in GARTNER_PAESI[paese]:
        for pagina in range(1, 20):
            r = http_get("https://jobs.gartner.com/jobs/", params={"country": valore, "pagesize": 100, "page": pagina})
            if not r:
                break
            nuovi = 0
            for card in BeautifulSoup(r.text, "lxml").select("div.card-job"):
                a = card.select_one("a[href*='/jobs/job/']")
                if not a:
                    continue
                href = requests.compat.urljoin("https://jobs.gartner.com", a.get("href", ""))
                if href in visti:
                    continue
                visti.add(href)
                nuovi += 1
                titolo = a.get_text(" ", strip=True)
                a.extract()                              # il titolo non è una sede
                testo = card.get_text(" | ", strip=True)
                luogo = _citta_del_paese(paese, testo.replace("|", ";")) or ("remoto" if "Remote" in valore else "")
                out.append(_offerta(nome, titolo, href, luogo))
            if not nuovi:
                break
            time.sleep(0.2)
    print(f"   → {len(out)} offerte trovate")
    return out

# ============================================================
# 📧  GENERAZIONE EMAIL HTML
# ============================================================

AZIENDE = ("EY", "PwC", "Deloitte", "KPMG", "Accenture", "NTT DATA", "Bip", "Digital360", "Capgemini",
           "Roland Berger", "Simon-Kucher", "Gartner", "Oliver Wyman", "Grant Thornton")

PAESI = ["Italia", "Belgio", "Lussemburgo", "Irlanda"]
PAESI_TESTO = ", ".join(PAESI[:-1]) + " e " + PAESI[-1]

def _azienda(fonte):
    """"Accenture Irlanda" → "Accenture"; "EY" → "EY"."""
    for paese in PAESI:
        if fonte.endswith(" " + paese):
            return fonte[: -len(paese) - 1]
    return fonte

def _paese(fonte):
    """"Accenture Irlanda" → "Irlanda"; le fonti senza paese nel nome (EY, Bip, Digital360) sono italiane."""
    return next((p for p in PAESI if fonte.endswith(" " + p)), "Italia")

_GIORNI_SETT = ["lunedì", "martedì", "mercoledì", "giovedì", "venerdì", "sabato", "domenica"]
_MESI_NOME   = ["gennaio", "febbraio", "marzo", "aprile", "maggio", "giugno", "luglio",
                "agosto", "settembre", "ottobre", "novembre", "dicembre"]

def _data_estesa(d):
    """'giovedì 15 ottobre 2026' senza dipendere dal locale del sistema
    (su GitHub Actions %B darebbe il mese in inglese)."""
    return f"{_GIORNI_SETT[d.weekday()]} {d.day} {_MESI_NOME[d.month - 1]} {d.year}"

def _data_relativa(data):
    """Rende uniformi le date delle varie fonti: 'oggi', 'ieri', '3 giorni fa',
    oltre la settimana '2 ott'. Se la data non è riconoscibile la mostra com'è."""
    eta = _eta_giorni(data)
    if eta is None:
        return re.sub(r"(?i)^offerta pubblicata\s+", "", (data or "").strip())
    if eta <= 0:
        return "oggi"
    if eta == 1:
        return "ieri"
    if eta < 7:
        return f"{eta} giorni fa"
    d = datetime.now() - timedelta(days=eta)
    return f"{d.day} {_MESI_NOME[d.month - 1][:3]}"

def _ancora(azienda):
    return "f-" + re.sub(r"[^a-z0-9]+", "-", azienda.lower()).strip("-")

def _etichette(titolo):
    """Livello e area dedotti dal titolo con ETICHETTE_LIVELLO / ETICHETTE_AREA."""
    t = titolo or ""
    risultato = []
    for regole in (ETICHETTE_LIVELLO, ETICHETTE_AREA):
        for nome, pattern in regole:
            if re.search(pattern, t, re.I):
                risultato.append(nome)
                break
    return risultato

def conta_offerte(n: int) -> str:
    """'1 nuova offerta', '5 nuove offerte' (anche '0 nuove offerte')."""
    return f"{n} nuova offerta" if n == 1 else f"{n} nuove offerte"

# ---------- Filtro personale (solo la copia del proprietario) ----------
def carica_filtro():
    if FILTRO_DIR not in sys.path:
        sys.path.append(FILTRO_DIR)
    import yaml
    from aggregator.filters import Filtro
    with open(os.path.join(FILTRO_DIR, "config.yaml"), encoding="utf-8") as f:
        return Filtro(yaml.safe_load(f))

def _citta(location):
    """"EY Italia · Milano" → "Milano"; "Bip Italia" → ""."""
    parti = [p.strip() for p in (location or "").split("·") if p.strip()]
    return ", ".join(p for p in parti if _azienda(p) not in AZIENDE)

def _sede_per_filtro(fonte, location):
    """"EY Italia · Milano" → "Milano"; se manca la città resta il paese ("Bip Italia" → "Italia")."""
    if _citta(location):
        return _citta(location)
    for nome in [p.strip() for p in (location or "").split("·")] + [fonte]:
        if _azienda(nome) != nome:
            return nome[len(_azienda(nome)) + 1:]
    return ""

def applica_filtro(tutte, filtro):
    """→ {"match", "controllare", "esclusi"}, ognuno {fonte: [offerte con "motivo"]}."""
    from aggregator.filters import CONTROLLARE, MATCH
    from aggregator.models import Offerta
    gruppi = {"match": {}, "controllare": {}, "esclusi": {}}
    for fonte, offerte in tutte.items():
        for o in offerte:
            esito = filtro.valuta(Offerta(
                data=oggi_italia(), azienda=_azienda(fonte), ruolo=o.get("titolo") or "",
                sede=_sede_per_filtro(fonte, o.get("location")), link=o.get("url") or "", fonte="Big4 Jobs"))
            nome = {MATCH: "match", CONTROLLARE: "controllare"}.get(esito.sezione, "esclusi")
            gruppi[nome].setdefault(fonte, []).append({**o, "motivo": esito.motivo})
    return gruppi

def prepara_copia_personale(tutte, totale_trovate, problemi=None, **altro):
    """→ (html, oggetto) della copia filtrata. Se il filtro non funziona la copia
    resta completa, con un avviso: gli altri destinatari non se ne accorgono."""
    oggi = f"{datetime.now():%d/%m/%Y}"
    try:
        gruppi  = applica_filtro(tutte, carica_filtro())
        html, _ = genera_html(tutte, totale_trovate, problemi, gruppi=gruppi, **altro)
        return html, f"📰 Big4 Jobs {oggi} — {_conta_gruppi(gruppi)}"
    except Exception as e:
        print(f"⚠️  Filtro personale non applicato: {type(e).__name__}: {e}")
        avviso = ("avviso", "Filtro personale", f"non applicato, elenco completo ({type(e).__name__})")
        html, totale = genera_html(tutte, totale_trovate, [avviso] + list(problemi or []), **altro)
        return html, f"📰 Big4 Jobs {oggi} — {conta_offerte(totale)}"

def _conta_gruppi(gruppi):
    n = {k: sum(len(v) for v in g.values()) for k, g in gruppi.items()}
    if not n["match"] and not n["controllare"]:
        return "nessuna adatta" if n["esclusi"] else "nessuna offerta nuova"
    return ", ".join(f"{n[k]} {nome}" for k, nome in (("match", "match"), ("controllare", "da controllare")) if n[k])

def genera_html(tutte, totale_trovate, problemi=None, fonti=None, nascoste=None, avviate=None,
                gruppi=None):
    # gruppi (da applica_filtro): copia personale, divisa in Match / Da controllare / Escluse.
    # Stile ripreso dal design system di IBM (Carbon): bianco, grigio e nero, un solo
    # colore (blu) per i link, angoli vivi, titoli grandi e leggeri, niente ombre.
    # Layout a tabelle con stili inline: è l'unico modo affidabile per
    # Gmail, Outlook e Apple Mail (niente flex, gradienti o font da scaricare).
    esc      = html_lib.escape
    oggi_str = _data_estesa(datetime.now())
    totale   = sum(len(v) for v in tutte.values())
    # Footer: aziende (senza ripetere il paese) e paesi coperti
    aziende = list(dict.fromkeys(_azienda(f) for f in (fonti or AZIENDE)))
    testo_fonti = "siti carriere ufficiali di " + ", ".join(aziende)
    blu, inchiostro, grigio, fascia, linea = "#0f62fe", "#161616", "#525252", "#f4f4f4", "#e0e0e0"
    # Il font è dichiarato su ogni cella: Outlook non lo eredita dalla tabella
    font  = "font-family:'IBM Plex Sans','Helvetica Neue','Segoe UI',Roboto,Arial,sans-serif;"
    corpo_testo = f"{font}font-size:14px;line-height:20px;letter-spacing:.16px;"
    didascalia  = f"{font}font-size:12px;line-height:18px;letter-spacing:.32px;"
    tabella = '<table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0">'

    # Avviso diagnostico: compare solo se l'health check ha rilevato qualcosa
    avviso = ""
    if problemi:
        righe_pb = "".join(
            f'<div style="margin-top:4px;">{"🔴" if g == "bloccante" else "🟠"}&nbsp;'
            f'<strong>{esc(f)}</strong>: {esc(m)}</div>'
            for g, f, m in problemi)
        avviso = f"""
      <tr><td style="padding:0 0 24px;">{tabella}
        <tr><td bgcolor="#fcf4d6" style="background:#fcf4d6;border-left:3px solid #f1c21b;
                padding:12px 32px 12px 29px;{corpo_testo}color:{inchiostro};">
          <strong>Controllo automatico: fonti da verificare</strong>{righe_pb}</td></tr>
      </table></td></tr>"""

    # Sommario: una riga per paese con il numero di offerte per società, link alle sezioni
    righe_paesi = ""
    for paese in PAESI:
        voci = [f'<a href="#{_ancora(az)}" style="color:{blu};text-decoration:none;white-space:nowrap;">'
                f'{esc(_azienda(az))}&nbsp;{len(of)}</a>'
                for az, of in tutte.items() if of and _paese(az) == paese]
        if voci:
            righe_paesi += (
                f'<tr><td width="112" valign="top" style="width:112px;padding:10px 0;'
                f'border-top:1px solid {linea};{corpo_testo}color:{grigio};">{paese}</td>'
                f'<td valign="top" style="padding:6px 0;border-top:1px solid {linea};{corpo_testo}'
                f'line-height:28px;">{" &nbsp; ".join(voci)}</td></tr>')
    sommario = f"{tabella}{righe_paesi}</table>" if righe_paesi else ""

    def sezioni_di(elenco, prefisso=""):
        sezioni = ""
        for azienda, offerte in elenco.items():
            if not offerte: continue
            # Prima le più recenti; quelle senza data in fondo
            ordinate = sorted(offerte, key=lambda o: (_eta_giorni(o.get("data")) is None,
                                                      _eta_giorni(o.get("data")) or 0))
            voci = ""
            for i, o in enumerate(ordinate):
                quando = _data_relativa(o.get("data"))
                url    = esc(o.get("url") or "#")
                meta   = [esc(_citta(o.get("location")))] if _citta(o.get("location")) else []
                if quando:
                    meta.append(f'<strong style="color:{inchiostro};">{quando}</strong>'
                                if quando in ("oggi", "ieri") else esc(quando))
                meta += _etichette(o.get("titolo"))
                dettagli = f'<div>{" &nbsp;·&nbsp; ".join(meta)}</div>' if meta else ""
                if o.get("motivo"):
                    dettagli += f'<div>{esc(o["motivo"])}</div>'
                bordo = f"border-top:1px solid {linea};" if i else ""
                voci += f"""
          <tr><td colspan="2" style="padding:14px 0 0;{bordo}{font}font-size:18px;line-height:25px;">
            <a href="{url}" style="color:{inchiostro};text-decoration:none;">{esc(o.get('titolo') or 'N/D')}</a></td></tr>
          <tr><td valign="top" style="padding:4px 0 14px;{corpo_testo}color:{grigio};">{dettagli}</td>
            <td valign="top" align="right" style="{corpo_testo}white-space:nowrap;"><a href="{url}"
               style="display:inline-block;padding:4px 0 16px 16px;color:{blu};text-decoration:none;">Candidati&nbsp;→</a></td></tr>"""
            sezioni += f"""
      <tr><td id="{_ancora(prefisso + azienda)}" style="padding:0 0 12px;">{tabella}
          <tr><td bgcolor="{fascia}" style="background:{fascia};padding:10px 32px;{corpo_testo}
                  font-weight:600;color:{inchiostro};">{esc(azienda)}
            <span style="font-weight:400;color:{grigio};">&nbsp;{len(offerte)}</span></td></tr>
          <tr><td style="padding:0 32px;">{tabella}{voci}
          </table></td></tr>
      </table></td></tr>"""
        return sezioni

    def testata(nome, n):
        return f"""
      <tr><td style="padding:16px 32px 16px;{font}font-size:28px;line-height:36px;font-weight:300;
              color:{inchiostro};"><span>{nome}</span> <span style="color:{grigio};">{n}</span></td></tr>"""

    if gruppi is None:
        sezioni = sezioni_di(tutte)
    else:
        sezioni = ""
        for chiave, nome in (("match", "Match"), ("controllare", "Da controllare")):
            if gruppi[chiave]:
                sezioni += testata(nome, sum(len(v) for v in gruppi[chiave].values()))
                sezioni += sezioni_di(gruppi[chiave], chiave + "-")
        if gruppi["esclusi"]:
            sezioni += testata("Escluse dal filtro", sum(len(v) for v in gruppi["esclusi"].values()))
            righe = "".join(
                f'<tr><td style="padding:10px 0;border-top:1px solid {linea};{didascalia}color:{grigio};">'
                f'<a href="{esc(o.get("url") or "#")}" style="font-size:14px;color:{inchiostro};'
                f'text-decoration:underline;">{esc(o.get("titolo") or "N/D")}</a><br>'
                f'{esc(fonte)} · {esc(o["motivo"])}</td></tr>'
                for fonte, offerte in gruppi["esclusi"].items() for o in offerte)
            sezioni += f"""
      <tr><td style="padding:0 32px 16px;">{tabella}{righe}</table></td></tr>"""

    nota_nascoste = ""
    if nascoste:
        n = sum(nascoste.values())
        nota_nascoste = (
            f'{n} offert{"a" if n == 1 else "e"} compars{"a" if n == 1 else "e"} oggi ma '
            f'pubblicat{"a" if n == 1 else "e"} da più di {MAX_GIORNI_NUOVA} giorni non '
            f'{"è mostrata" if n == 1 else "sono mostrate"} ('
            + esc(", ".join(f"{k} {v}" for k, v in nascoste.items())) + ').<br>')

    if avviate:
        n = sum(avviate.values())
        nota_nascoste += (
            f"Fonti aggiunte da poco: {n} offerte già aperte sono state registrate senza "
            f"mostrarle (oggi compaiono solo quelle pubblicate negli ultimi {GIORNI_FONTE_NUOVA} "
            "giorni; da domani arriveranno tutte le nuove) — "
            + esc(", ".join(f"{k} {v}" for k, v in avviate.items())) + ".<br>")

    if sezioni:
        titolo = conta_offerte(totale)
        corpo  = sezioni
    else:
        titolo = "Nessuna offerta nuova oggi"
        corpo  = f"""
      <tr><td style="padding:0 32px 32px;{corpo_testo}color:{grigio};">
        Le {totale_trovate} offerte monitorate sono già state tutte segnalate nei giorni scorsi.
      </td></tr>"""

    anteprima = (f"{conta_offerte(totale)}: " + ", ".join(
        f"{az} {len(of)}" for az, of in tutte.items() if of)) if totale else \
        "Nessuna offerta nuova oggi"
    if gruppi is not None and totale:
        titolo = _conta_gruppi(gruppi).capitalize()
        anteprima = f"{titolo} su {conta_offerte(totale)}"
        sommario = f"{conta_offerte(totale)} oggi, divise dal tuo filtro"

    return f"""<!DOCTYPE html>
<html lang="it"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="color-scheme" content="light"><meta name="supported-color-schemes" content="light">
<!--[if mso]><style>td,a,div,span,strong{{font-family:Arial,sans-serif !important}}</style><![endif]-->
</head>
<body style="margin:0;padding:0;background:#ffffff;">
<div style="display:none;max-height:0;overflow:hidden;opacity:0;">{esc(anteprima)}</div>
<table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" bgcolor="#ffffff"
       style="background:#ffffff;">
  <tr><td align="center">
    <!--[if mso]><table role="presentation" width="640" cellpadding="0" cellspacing="0"><tr><td><![endif]-->
    <table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0"
           style="width:100%;max-width:640px;text-align:left;">
      <tr><td bgcolor="{fascia}" style="background:{fascia};padding:8px 32px;{didascalia}color:{grigio};">
        {oggi_str}</td></tr>
      <tr><td style="padding:32px 32px 0;{corpo_testo}font-weight:600;color:{inchiostro};">
        Big4 Jobs</td></tr>
      <tr><td style="padding:8px 32px 24px;{font}font-size:36px;line-height:44px;font-weight:300;
              color:{inchiostro};">{titolo}</td></tr>
      <tr><td style="padding:0 32px 24px;{corpo_testo}color:{grigio};">{sommario}</td></tr>
      {avviso}{corpo}
      <tr><td bgcolor="{inchiostro}" style="background:{inchiostro};padding:32px;{didascalia}color:#c6c6c6;">
          {nota_nascoste}{totale_trovate} offerte monitorate · Fonti: {esc(testo_fonti)} ({esc(PAESI_TESTO)})<br>
          Le etichette (livello e area) sono dedotte automaticamente dal titolo.</td></tr>
    </table>
    <!--[if mso]></td></tr></table><![endif]-->
  </td></tr>
</table>
</body></html>""", totale

# ============================================================
# 📤  INVIO EMAIL
# ============================================================

def _e_proprietario(indirizzo):
    nome = re.sub(r"[^a-z0-9]", "", indirizzo.lower().split("@")[0].split("+")[0])
    return bool(nome) and nome == re.sub(r"[^a-z0-9]", "", PROPRIETARIO.lower())

def invia_email(html_body, totale, personale=None):
    """Restituisce lo stato dell'invio: 'ok', 'auth' (credenziali rifiutate),
    'config' (secret mancanti) o 'errore'.
    personale: (html, oggetto) della copia filtrata per il proprietario del repo."""
    if not GMAIL_MITTENTE or not GMAIL_PASSWORD or not EMAIL_DESTINATARIO:
        mancanti = [n for n, v in [("GMAIL_MITTENTE", GMAIL_MITTENTE),
                                    ("GMAIL_PASSWORD", GMAIL_PASSWORD),
                                    ("EMAIL_DESTINATARIO", EMAIL_DESTINATARIO)] if not v]
        print(f"❌ Secret mancanti o vuoti: {', '.join(mancanti)}")
        return "config"

    # Supporta più destinatari separati da virgola nel secret EMAIL_DESTINATARIO
    # Separatori ammessi: virgola, punto e virgola, spazio, a capo.
    # dict.fromkeys rimuove eventuali doppioni mantenendo l'ordine.
    destinatari = list(dict.fromkeys(
        d.strip() for d in re.split(r"[,;\s]+", EMAIL_DESTINATARIO) if d.strip()))

    oggetto = f"📰 Big4 Jobs {datetime.now():%d/%m/%Y} — {conta_offerte(totale)}"

    def messaggio(per):
        # Una mail separata per ogni destinatario, come le newsletter: nel
        # campo "A" c'è solo il suo indirizzo e nessuno vede gli altri.
        corpo, titolo  = personale if personale and _e_proprietario(per) else (html_body, oggetto)
        msg            = MIMEMultipart("alternative")
        msg["Subject"] = titolo
        msg["From"]    = GMAIL_MITTENTE
        msg["To"]      = per
        msg.attach(MIMEText(corpo, "html", "utf-8"))
        return msg.as_string()

    # Anche il mittente riceve la sua copia (una sola volta, senza doppioni).
    invio_a = list(dict.fromkeys(([GMAIL_MITTENTE] if COPIA_AL_MITTENTE else []) + destinatari))
    inviate, rifiutati = set(), set()
    if personale and not any(_e_proprietario(d) for d in invio_a):
        print("⚠️  Nessun destinatario corrisponde al proprietario del repo: copia filtrata non inviata")

    # Errori temporanei (rete, Gmail momentaneamente non disponibile): si
    # riprova solo per chi non l'ha ancora ricevuta. Le credenziali rifiutate
    # invece non si risolvono riprovando.
    attese = (0, 10, 30)
    for tentativo, attesa in enumerate(attese, 1):
        mancanti = [d for d in invio_a if d not in inviate and d not in rifiutati]
        if not mancanti:
            break
        time.sleep(attesa)
        try:
            with smtplib.SMTP_SSL("smtp.gmail.com", 465, timeout=60) as s:
                s.login(GMAIL_MITTENTE, GMAIL_PASSWORD)
                for per in mancanti:
                    try:
                        s.sendmail(GMAIL_MITTENTE, [per], messaggio(per))
                        inviate.add(per)
                    except smtplib.SMTPRecipientsRefused:
                        # log pubblici: mai l'indirizzo, solo la posizione nella lista
                        print(f"❌ Indirizzo n. {invio_a.index(per) + 1} rifiutato da Gmail")
                        rifiutati.add(per)
        except smtplib.SMTPAuthenticationError:
            print("❌ Errore autenticazione → rigenera App Password su myaccount.google.com")
            return "auth"
        except Exception as e:
            # log pubblici: il testo dell'eccezione può contenere indirizzi
            print(f"❌ Errore invio (tentativo {tentativo}/{len(attese)}): "
                  f"{type(e).__name__} {getattr(e, 'smtp_code', '')}".rstrip())

    if not inviate:
        return "errore"
    non_arrivate = len(invio_a) - len(inviate)
    print(f"✅ Email inviata a {len(inviate)} destinatari (una mail separata per ciascuno)"
          + (f" — ⚠️ {non_arrivate} non raggiunti" if non_arrivate else ""))
    # Se almeno una è partita si considera inviata: riprovare domani
    # manderebbe un doppione a chi l'ha già ricevuta.
    return "ok"

# ============================================================
# 🚀  MAIN
# ============================================================

def elenco_fonti():
    """(nome, funzione) di tutte le fonti, raggruppate per paese: l'ordine è
    quello delle sezioni nell'email. I nomi si risolvono al momento della
    chiamata (così i test possono sostituire le funzioni)."""
    g = globals()
    def f(nome_fn, *args):
        return lambda: g[nome_fn](*args)
    return [
        # Italia (EY: il board Yello copre anche il Belgio)
        ("EY",                    f("scrape_ey")),
        ("EY Italia",             f("scrape_ey_experienced", "Italia")),
        ("PwC Italia",            f("scrape_pwc_italia")),
        ("Deloitte Italia",       f("scrape_deloitte", "Italia")),
        ("KPMG Italia",           f("scrape_kpmg")),
        ("Accenture Italia",      f("scrape_accenture", "Italia")),
        ("NTT DATA Italia",       f("scrape_nttdata")),
        ("Capgemini Italia",      f("scrape_capgemini", "Italia")),
        ("Bip",                   f("scrape_bip")),
        ("Digital360",            f("scrape_digital360")),
        ("Roland Berger Italia",  f("scrape_roland_berger", "Italia")),
        ("Simon-Kucher Italia",   f("scrape_simon_kucher", "Italia")),
        ("Oliver Wyman Italia",   f("scrape_oliver_wyman", "Italia")),
        ("Gartner Italia",        f("scrape_gartner", "Italia")),
        # Belgio
        ("EY Belgio",             f("scrape_ey_experienced", "Belgio")),
        ("PwC Belgio",            f("scrape_pwc_belgio")),
        ("Deloitte Belgio",       f("scrape_deloitte", "Belgio")),
        ("KPMG Belgio",           f("scrape_kpmg_belgio")),
        ("Accenture Belgio",      f("scrape_accenture", "Belgio")),
        ("NTT DATA Belgio",       f("scrape_nttdata_paese", "Belgio")),
        ("Capgemini Belgio",      f("scrape_capgemini", "Belgio")),
        ("Grant Thornton Belgio", f("scrape_grant_thornton_belgio")),
        ("Roland Berger Belgio",  f("scrape_roland_berger", "Belgio")),
        ("Simon-Kucher Belgio",   f("scrape_simon_kucher", "Belgio")),
        ("Oliver Wyman Belgio",   f("scrape_oliver_wyman", "Belgio")),
        ("Gartner Belgio",        f("scrape_gartner", "Belgio")),
        # Lussemburgo
        ("EY Lussemburgo",        f("scrape_ey_experienced", "Lussemburgo")),
        ("PwC Lussemburgo",       f("scrape_pwc_paese", "Lussemburgo")),
        ("Deloitte Lussemburgo",  f("scrape_deloitte_lussemburgo")),
        ("KPMG Lussemburgo",      f("scrape_kpmg_lussemburgo")),
        ("Accenture Lussemburgo", f("scrape_accenture", "Lussemburgo")),
        ("NTT DATA Lussemburgo",  f("scrape_nttdata_paese", "Lussemburgo")),
        ("Capgemini Lussemburgo", f("scrape_capgemini", "Lussemburgo")),
        # Irlanda
        ("EY Irlanda",            f("scrape_ey_experienced", "Irlanda")),
        ("PwC Irlanda",           f("scrape_pwc_paese", "Irlanda")),
        ("Deloitte Irlanda",      f("scrape_deloitte_irlanda")),
        ("Accenture Irlanda",     f("scrape_accenture", "Irlanda")),
        ("NTT DATA Irlanda",      f("scrape_nttdata_paese", "Irlanda")),
        ("Capgemini Irlanda",     f("scrape_capgemini", "Irlanda")),
        ("Grant Thornton Irlanda", f("scrape_grant_thornton_irlanda")),
        ("Gartner Irlanda",       f("scrape_gartner", "Irlanda")),
    ]

def main():
    print(f"\n{'='*55}")
    print(f"  BIG4 JOB NEWSLETTER  {datetime.now():%d/%m/%Y %H:%M}")
    print(f"{'='*55}\n")

    try:
        seen, storico = carica_seen()
    except SeenIlleggibile as e:
        # Nessun invio e nessuna scrittura: il file va sistemato a mano
        # (di solito basta ripristinarne la versione precedente da git).
        print(f"❌ {e}")
        print("   Run interrotta: senza lo storico tutte le offerte risulterebbero nuove.")
        sys.exit(1)
    seen_iniziale = set(seen)

    # Il workflow può partire più volte al giorno (più orari di riserva perché
    # la pianificazione di GitHub arriva anche con ore di ritardo): la prima
    # run che parte invia, le altre si fermano qui. NEWSLETTER_FORZA=true
    # (avvio manuale con "forza") invia comunque.
    forza = os.environ.get("NEWSLETTER_FORZA", "").strip().lower() in ("1", "true", "yes", "si", "sì")
    if not forza and leggi_ultimo_invio() == oggi_italia():
        print(f"✅ Newsletter di oggi ({oggi_italia()}) già inviata: niente da fare.")
        return

    scrapers = elenco_fonti()

    tutte_trovate = {}
    tutte_nuove   = {}
    errori_scraper = {}   # scraper che hanno sollevato un'eccezione
    nascoste       = {}   # fonte → n. offerte nuove ma pubblicate da troppo tempo
    avviate        = {}   # fonte nuova → n. offerte già aperte registrate senza mostrarle
    gia_note = {f for run in storico if isinstance(run.get("conteggi"), dict)
                for f, n in run["conteggi"].items() if n}

    for nome, fn in scrapers:
        try:
            offerte = fn() or []
            # EY Italia/Belgio: le offerte già presenti nel board Yello ("EY")
            # non si ripetono nella sezione di careers.ey.com
            if nome in ("EY Italia", "EY Belgio") and tutte_trovate.get("EY"):
                yello = {_titolo_norm(o.get("titolo")) for o in tutte_trovate["EY"]}
                prima = len(offerte)
                offerte = [o for o in offerte if _titolo_norm(o.get("titolo")) not in yello]
                if prima > len(offerte):
                    print(f"   → {prima - len(offerte)} già presenti nel board EY (Yello): tolte")
            tutte_trovate[nome] = offerte
            if offerte:
                nuove, seen = filtra_nuove(nome, offerte, seen)
                if storico and nome not in gia_note:
                    # Prima run (riuscita) di una fonte aggiunta da poco
                    recenti = [o for o in nuove
                               if _eta_giorni(o.get("data")) is not None
                               and _eta_giorni(o.get("data")) <= GIORNI_FONTE_NUOVA]
                    if len(recenti) < len(nuove):
                        avviate[nome] = len(nuove) - len(recenti)
                        print(f"   → fonte nuova: {avviate[nome]} offerte già aperte registrate "
                              f"senza mostrarle (si mostrano solo quelle degli ultimi "
                              f"{GIORNI_FONTE_NUOVA} giorni)")
                    nuove = recenti
                if MAX_GIORNI_NUOVA is not None:
                    recenti = [o for o in nuove
                               if (_eta_giorni(o.get("data")) or 0) <= MAX_GIORNI_NUOVA
                               or _da_recuperare(nome, o)]
                    if len(recenti) < len(nuove):
                        nascoste[nome] = len(nuove) - len(recenti)
                        print(f"   → {nascoste[nome]} non mostrate: pubblicate da più di "
                              f"{MAX_GIORNI_NUOVA} giorni")
                    nuove = recenti
                if nuove:
                    tutte_nuove[nome] = nuove
        except Exception as e:
            print(f"   ❌ {nome}: {e}")
            tutte_trovate[nome] = []
            errori_scraper[nome] = str(e)
        time.sleep(1)

    conteggi        = {n: len(tutte_trovate.get(n, [])) for n, _ in scrapers}
    nuove_per_fonte = {n: len(tutte_nuove.get(n, []))   for n, _ in scrapers}

    # --- Health check: confronta con lo storico prima di aggiornarlo ---
    problemi = health_check(conteggi, nuove_per_fonte, storico)
    for nome, err in errori_scraper.items():
        problemi.insert(0, ("bloccante", nome, f"eccezione durante lo scraping: {err}"))

    # Lo storico si aggiorna comunque, così la mediana resta rappresentativa
    storico = storico + [{"data": datetime.now().strftime("%Y-%m-%d"), "conteggi": conteggi}]

    totale_trovate = sum(conteggi.values())
    totale_nuove   = sum(nuove_per_fonte.values())

    print("\n📊 Riepilogo:")
    for n in [s[0] for s in scrapers]:
        cop = ""
        if n in COPERTURA:
            racc, dich = COPERTURA[n]
            cop = f" · copertura {racc}/{dich}"
        print(f"   {n:15s}→ {conteggi[n]:3d} trovate · {nuove_per_fonte[n]:3d} nuove{cop}")
    print(f"   {'TOTALE':15s}→ {totale_trovate:3d} trovate · {totale_nuove:3d} nuove\n")

    if problemi:
        print("🩺 Health check — anomalie rilevate:")
        for gravita, fonte, msg in problemi:
            print(f"   {'🔴' if gravita=='bloccante' else '🟠'} [{gravita}] {fonte}: {msg}")
    else:
        print("🩺 Health check: tutte le fonti nella norma ✅")

    if nascoste:
        print(f"   ({sum(nascoste.values())} offerte non mostrate perché pubblicate da più di "
              f"{MAX_GIORNI_NUOVA} giorni: " + ", ".join(f"{k} {v}" for k, v in nascoste.items()) + ")")

    dettagli     = dict(fonti=[n for n, _ in scrapers], nascoste=nascoste, avviate=avviate)
    html, totale = genera_html(tutte_nuove, totale_trovate, problemi, **dettagli)
    personale    = prepara_copia_personale(tutte_nuove, totale_trovate, problemi, **dettagli)
    stato_invio  = invia_email(html, totale, personale=personale)

    # Le offerte si segnano come "viste" SOLO se l'email è partita: se l'invio
    # fallisce, domani verranno riproposte invece di andare perse. Lo storico
    # dei conteggi si salva in ogni caso.
    if stato_invio == "ok":
        salva_seen(seen, storico, ultimo_invio=oggi_italia())
    else:
        print("⚠️  Email non inviata: le offerte di oggi NON vengono segnate come viste")
        salva_seen(seen_iniziale, storico)
    print("\n✨ Done!\n")

    # --- Esito del workflow ---
    # Si esce con codice 1 (run rossa su GitHub → notifica automatica via email)
    # solo per i problemi che l'email da sola non può segnalare o che sono gravi.
    motivi_fallimento = []
    if stato_invio == "auth":
        motivi_fallimento.append("autenticazione SMTP rifiutata (App Password Gmail scaduta o revocata)")
    elif stato_invio == "config":
        motivi_fallimento.append("secret GitHub mancanti o vuoti")
    elif stato_invio == "errore":
        motivi_fallimento.append("invio email fallito")
    bloccanti = [p for p in problemi if p[0] == "bloccante"]
    if bloccanti:
        motivi_fallimento.append(f"{len(bloccanti)} scraper senza risultati: "
                                 + ", ".join(p[1] for p in bloccanti))

    if motivi_fallimento:
        print("❌ Run marcata come FALLITA per:")
        for m in motivi_fallimento:
            print(f"   · {m}")
        sys.exit(1)

if __name__ == "__main__":
    main()
