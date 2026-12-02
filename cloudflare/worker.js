// Avvia la newsletter alle 07:35 italiane; lo script raccoglie le offerte
// (~25-30 min) e invia alle 08:30 in punto. La pianificazione di GitHub Actions
// arriva con 8-18 ore di ritardo; un workflow_dispatch parte invece in pochi
// secondi. Il cron del workflow resta come riserva: la prima run che parte
// invia, le altre trovano "ultimo_invio" = oggi e si fermano.
//
// Secret richiesto: GITHUB_TOKEN (fine-grained, solo questo repo,
// permesso "Actions: Read and write").

const REPO = "francyrussotti/BIG4-Jobs-Newsletter";
const WORKFLOW = "newsletter.yml";
const REF = "main";

async function avvia(env) {
  if (!env.GITHUB_TOKEN) throw new Error("secret GITHUB_TOKEN mancante");
  const url = `https://api.github.com/repos/${REPO}/actions/workflows/${WORKFLOW}/dispatches`;
  let ultimo = "";
  for (let tentativo = 1; tentativo <= 3; tentativo++) {
    const r = await fetch(url, {
      method: "POST",
      headers: {
        Authorization: `Bearer ${env.GITHUB_TOKEN}`,
        Accept: "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": "newsletter-trigger",
      },
      body: JSON.stringify({ ref: REF }),
    });
    if (r.status === 204 || r.status === 200) {
      console.log(`dispatch ok (tentativo ${tentativo})`);
      return;
    }
    ultimo = `${r.status} ${await r.text()}`;
    console.log(`dispatch fallito (tentativo ${tentativo}): ${ultimo}`);
    // 401/403/404 = token o permessi sbagliati: inutile riprovare
    if ([401, 403, 404, 422].includes(r.status)) break;
    await new Promise((ok) => setTimeout(ok, 5000 * tentativo));
  }
  throw new Error(`dispatch fallito: ${ultimo}`);
}

// I cron di Cloudflare sono in UTC: ogni orario è pianificato sia per l'ora
// solare sia per quella legale, e si avvia solo quello che in Italia cade
// all'ora giusta. cron → ora italiana attesa (07:35 avvio, 08:05 riserva se
// il primo dispatch è fallito; se la newsletter è già partita si ferma subito).
const TURNI = { "35 5 * * *": 7, "35 6 * * *": 7, "5 6 * * *": 8, "5 7 * * *": 8 };

function oraItalia(ms) {
  return Number(new Intl.DateTimeFormat("en-GB", {
    timeZone: "Europe/Rome", hour: "2-digit", hourCycle: "h23",
  }).format(new Date(ms)));
}

export default {
  async scheduled(event, env, ctx) {
    const ora = oraItalia(event.scheduledTime);
    if (ora !== TURNI[event.cron]) {
      console.log(`cron ${event.cron}: in Italia sono le ${ora}, non è il turno giusto`);
      return;
    }
    await avvia(env);
  },
  // Nessun endpoint pubblico: nessuno può avviare la newsletter dall'esterno.
  async fetch() {
    return new Response("Not found", { status: 404 });
  },
};
