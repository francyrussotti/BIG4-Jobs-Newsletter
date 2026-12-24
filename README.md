# BIG4-Jobs-Newsletter

Ogni mattina invia le nuove offerte delle società di consulenza a tutti i destinatari
(secret `EMAIL_DESTINATARIO`).

## Copia filtrata

La copia di chi possiede il repo è divisa in Match, Da controllare ed Escluse (con il motivo).
Gli altri destinatari e la casella mittente ricevono l'elenco completo.

- Le regole stanno in `config.yaml` di [jobs-aggregator](https://github.com/francyrussotti/jobs-aggregator),
  le stesse usate da Paris Calling: il workflow le scarica a ogni esecuzione.
- Il proprietario si riconosce dal nome utente GitHub, uguale all'indirizzo prima della @ senza punti.
- Se le regole non si caricano, la copia arriva completa con un avviso in alto.
