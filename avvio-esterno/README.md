# Timer esterno (Cloudflare Worker)

Avvia i workflow con `workflow_dispatch` all'ora italiana esatta, perché il cron
di GitHub Actions parte con ore di ritardo.

| Workflow        | Ora italiana | Note                                   |
|-----------------|--------------|----------------------------------------|
| newsletter.yml  | 07:15        | in casella entro le 08:00 (25-35 min)  |
| verifica.yml    | 15:17        | lontana dalla newsletter, niente 429   |

I cron restano in `newsletter.yml` solo come riserva (06:37 e 07:37 UTC): se il
Worker ha già fatto partire la newsletter, si fermano subito.

## Setup (una volta)

1. GitHub → Settings → Developer settings → Fine-grained tokens → Generate:
   repository *solo* `BIG4-Jobs-Newsletter`, permesso **Actions: Read and write**.
   Scadenza: la più lunga possibile, e segnarsela.
2. Deploy: `npx wrangler deploy` da questa cartella.
3. Secret: `npx wrangler secret put GITHUB_TOKEN` (oppure dashboard Cloudflare →
   Workers → big4-newsletter-timer → Settings → Variables and Secrets).

Quando il token scade il Worker riceve 401: la newsletter parte lo stesso dal
cron di riserva, ma in ritardo. Log: dashboard Cloudflare → Worker → Logs.
