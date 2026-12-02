# BIG4-Jobs-Newsletter
## Avvio puntuale (Cloudflare Worker)

Il cron di GitHub Actions arriva con 8-18 ore di ritardo. L'avvio principale è
il Worker `big4-newsletter-trigger` (`cloudflare/`), che alle 04:07 UTC (e alle
05:37 come riserva) chiama `workflow_dispatch` su `newsletter.yml`.
Richiede il secret `GITHUB_TOKEN` sul Worker: token fine-grained limitato a
questo repo con permesso **Actions: Read and write**.
