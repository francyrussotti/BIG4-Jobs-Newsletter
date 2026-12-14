// Timer esterno per la newsletter.
//
// Il cron di GitHub Actions parte con molte ore di ritardo (dicembre 2026:
// cron delle 03:07 UTC avviato tra le 16:20 e le 19:20 UTC). Un avvio con
// workflow_dispatch invece parte in pochi secondi, quindi l'orario lo decide
// questo Worker di Cloudflare.
//
// I cron di Cloudflare sono in UTC e non seguono l'ora legale: per ogni job
// ci sono due cron (ora solare e ora legale) e il Worker avvia il workflow
// solo in quello che cade all'ora italiana voluta.
//
// Secret richiesto: GITHUB_TOKEN = token fine-grained limitato a questo
// repository, permesso "Actions: Read and write".

const REPO = "francyrussotti/BIG4-Jobs-Newsletter";
const REF = "main";

// ora italiana (0-23) → workflow da avviare
export const JOBS = [
  { oraItalia: 7, workflow: "newsletter.yml" },   // 07:15 → in casella entro le 08:00
  { oraItalia: 15, workflow: "verifica.yml" },    // 15:17 → lontano dalla newsletter
];

export function oraItalia(date) {
  return Number(
    new Intl.DateTimeFormat("en-GB", {
      timeZone: "Europe/Rome",
      hour: "2-digit",
      hourCycle: "h23",
    }).format(date)
  );
}

export function workflowDaAvviare(date) {
  const ora = oraItalia(date);
  return JOBS.filter((j) => j.oraItalia === ora).map((j) => j.workflow);
}

async function avvia(workflow, env) {
  const res = await fetch(
    `https://api.github.com/repos/${REPO}/actions/workflows/${workflow}/dispatches`,
    {
      method: "POST",
      headers: {
        Authorization: `Bearer ${env.GITHUB_TOKEN}`,
        Accept: "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": "big4-newsletter-timer",
      },
      body: JSON.stringify({ ref: REF }),
    }
  );
  if (res.status !== 204) {
    throw new Error(`${workflow}: GitHub ha risposto ${res.status} ${await res.text()}`);
  }
  console.log(`${workflow}: avviato`);
}

export default {
  async scheduled(event, env, ctx) {
    const workflows = workflowDaAvviare(new Date(event.scheduledTime));
    if (workflows.length === 0) {
      console.log("Cron fuori dall'ora italiana prevista (cambio ora legale/solare): niente da fare");
      return;
    }
    for (const w of workflows) await avvia(w, env);
  },
};
