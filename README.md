# BIG4-Jobs-Newsletter
## Avvio puntuale (Cloudflare Worker)

La newsletter arriva alle **08:30** (ora italiana). Il cron di GitHub Actions
arriva con 8-18 ore di ritardo, quindi l'avvio principale è il Worker
`big4-newsletter-trigger` (`cloudflare/`): alle 07:35 italiane chiama
`workflow_dispatch` su `newsletter.yml`, lo script raccoglie le offerte e
aspetta le 08:30 per inviare (`ORARIO_INVIO` in `job_newsletter.py`). Alle
08:05 c'è un secondo dispatch di riserva; i cron di GitHub (08:37/09:37 UTC)
restano come ultima riserva.
Richiede il secret `GITHUB_TOKEN` sul Worker: token fine-grained limitato a
questo repo con permesso **Actions: Read and write**.
