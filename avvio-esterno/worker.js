// Timer esterno della newsletter (Cloudflare Worker "big4-newsletter-trigger").
//
// Il cron di GitHub Actions parte con molte ore di ritardo (dicembre 2026:
// cron delle 03:07 UTC avviato tra le 16:20 e le 19:20 UTC). Un avvio con
// workflow_dispatch invece parte in pochi secondi, quindi l'orario lo decide
// questo Worker.
//
// Un solo cron Cloudflare, ogni ora ai :15 UTC (il piano Free ha 5 cron per
// account). Il Worker guarda l'ora italiana, così l'ora legale è gestita da sé:
//   07:15 → newsletter (25-35 min di scraping, in casella entro le 08:00)
//   08:15 → newsletter di riserva: se quella delle 07:15 è partita, la run vede
//           "ultimo_invio" = oggi in seen_jobs.json e si ferma subito
//   15:15 → verifica fonti, lontana dalla newsletter (niente 429)
//
// Secret richiesto: GITHUB_TOKEN = token fine-grained limitato a questo
// repository, permesso "Actions: Read and write".

const REPO = "francyrussotti/BIG4-Jobs-Newsletter";
const REF = "main";

// ora italiana (0-23) → workflow da avviare
export const TURNI = {
  7: ["newsletter.yml"],
  8: ["newsletter.yml"],
  15: ["verifica.yml"],
};

export function oraItalia(ms) {
  return Number(
    new Intl.DateTimeFormat("en-GB", {
      timeZone: "Europe/Rome",
      hour: "2-digit",
      hourCycle: "h23",
    }).format(new Date(ms))
  );
}

export function workflowDaAvviare(ms) {
  return TURNI[oraItalia(ms)] || [];
}

async function avvia(workflow, env) {
  if (!env.GITHUB_TOKEN) throw new Error("secret GITHUB_TOKEN mancante");
  const url = `https://api.github.com/repos/${REPO}/actions/workflows/${workflow}/dispatches`;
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
      console.log(`${workflow}: dispatch ok (tentativo ${tentativo})`);
      return;
    }
    ultimo = `${r.status} ${await r.text()}`;
    console.log(`${workflow}: dispatch fallito (tentativo ${tentativo}): ${ultimo}`);
    // token o permessi sbagliati: inutile riprovare
    if ([401, 403, 404, 422].includes(r.status)) break;
    await new Promise((ok) => setTimeout(ok, 5000 * tentativo));
  }
  throw new Error(`${workflow}: dispatch fallito: ${ultimo}`);
}

export default {
  async scheduled(event, env, ctx) {
    for (const w of workflowDaAvviare(event.scheduledTime)) await avvia(w, env);
  },
  // Nessun endpoint pubblico: nessuno può avviare la newsletter dall'esterno.
  async fetch() {
    return new Response("Not found", { status: 404 });
  },
};
