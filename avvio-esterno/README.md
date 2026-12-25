# Timer esterno (Cloudflare Worker `big4-newsletter-trigger`)

Avvia i workflow con `workflow_dispatch` all'ora italiana esatta, perché il cron
di GitHub Actions parte con ore di ritardo. Un solo cron Cloudflare (`15 * * * *`,
il piano Free ha 5 cron per account); il Worker sceglie in base all'ora italiana:

| Ora italiana | Workflow        | Note                                         |
|--------------|-----------------|----------------------------------------------|
| 07:15        | newsletter.yml  | in casella entro le 08:00 (25-35 min)        |
| 08:15        | newsletter.yml  | riserva: si ferma subito se già inviata      |
| 15:15        | verifica.yml    | lontana dalla newsletter, niente 429         |

I cron in `newsletter.yml` restano come ultima riserva.

## Setup

1. GitHub → Settings → Developer settings → Fine-grained tokens → Generate:
   repository *solo* `BIG4-Jobs-Newsletter`, permesso **Actions: Read and write**.
   Scadenza: la più lunga possibile, e segnarsela.
2. Deploy: `npx wrangler deploy` da questa cartella.
3. Secret: `npx wrangler secret put GITHUB_TOKEN` (oppure dashboard Cloudflare →
   Workers → big4-newsletter-trigger → Settings → Variables and Secrets).

Senza secret (o con token scaduto) il Worker fallisce in silenzio e la newsletter
parte dal cron GitHub, con ore di ritardo. Log: dashboard Cloudflare → Worker → Logs.
