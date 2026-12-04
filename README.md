# Fulfilo HA

Arata in Home Assistant stocul din [Fulfilo](https://api.fulfilo.tech) (API v1.0). Are doua parti:

- **Add-on `Fulfilo Stock`** (`fulfilo_stock/`): vorbeste cu API-ul Fulfilo, tine stocul intr-un SQLite local, are o pagina web proprie (panou in bara laterala) si un API intern.
- **Integrare custom `Fulfilo Stock`** (`custom_components/fulfilo_stock/`): citeste de la add-on si creeaza senzori in Home Assistant.

## Cum se reimprospateaza stocul

Regula: **la o comanda noua in Fulfilo; daca nu apare nicio comanda, o data la 24 de ore.**

1. La fiecare `order_poll_seconds` (implicit 120 s) add-on-ul cere prima pagina din `GET /v1/orders` (cele mai noi primele) si compara id-urile cu cele deja vazute. Cererea e mica.
2. Daca exista o comanda noua → cere tot stocul din `GET /v1/products` (paginat) si il salveaza.
3. Daca au trecut `full_refresh_hours` (implicit 24) de la ultima reimprospatare → o face oricum.
4. La prima pornire face o reimprospatare initiala; comenzile existente atunci nu conteaza ca „noi”.
5. O comanda e marcata „vazuta” abia dupa ce reimprospatarea a reusit, deci daca Fulfilo e picat, reincearca la urmatoarea verificare.
6. Raspuns 429 → asteapta `Retry-After`. Raspuns gol de produse → pastreaza datele vechi.

Integrarea HA citeste de la add-on la fiecare minut (cerere locala), deci nu incarca API-ul Fulfilo.

## Instalare

### 1. Repo git
Inlocuieste `Polbaci` din `repository.yaml`, `fulfilo_stock/config.yaml` si `custom_components/fulfilo_stock/manifest.json` cu contul tau GitHub si urca repo-ul.

### 2. Add-on
Setari → Add-ons → Magazin add-on-uri → ⋮ → Repository-uri → adauga URL-ul repo-ului → instaleaza **Fulfilo Stock**.
In **Configuration** pune `api_token` (din contul Fulfilo, sectiunea API) si porneste add-on-ul. Token-ul ramane doar in configuratia add-on-ului; nu apare in cod, in API-ul intern sau in jurnale.

Optiuni:

| Optiune | Implicit | Rol |
|---|---|---|
| `api_token` | – | Token bearer Fulfilo |
| `base_url` | `https://api.fulfilo.tech/api` | Adresa API |
| `order_poll_seconds` | 120 | Cat de des cauta comenzi noi |
| `full_refresh_hours` | 24 | Reimprospatare fortata daca nu apar comenzi |
| `subtract_reserved` | true | Disponibil = stoc − rezervat (vezi mai jos) |
| `exclude_skus` | `[]` | Lista de SKU-uri ascunse complet (ex. ambalaje): nu apar in pagina web, in senzori, in totaluri sau alerte. Litere mari/mici nu conteaza |
| `hide_out_of_stock` | false | Ascunde si produsele cu stoc disponibil 0 (atunci contorul „Epuizate" ramane 0) |
| `log_level` | info | |

### 3. Integrare (HACS)
HACS → ⋮ → Repository personalizat → URL-ul repo-ului, categoria *Integration* → instaleaza → reporneste Home Assistant → Setari → Dispozitive si servicii → Adauga integrare → **Fulfilo Stock**.
Hostname-ul add-on-ului apare in pagina add-on-ului (Info → Hostname), de forma `xxxxxxxx-fulfilo-stock`; portul e 8099.

### 4. Dashboard
Lipeste `dashboard/fulfilo-stock.yaml` ca vedere noua (editor brut). Add-on-ul are si pagina proprie, **Stoc Fulfilo**, in bara laterala. Exemplu de notificare pentru stoc mic: `dashboard/automation-low-stock.yaml`.

## Entitati create
`sensor.fulfilo_total_available`, `sensor.fulfilo_products`, `sensor.fulfilo_low_stock_products`, `sensor.fulfilo_out_of_stock_products`, `sensor.fulfilo_last_sync`, `button.fulfilo_refresh_now`, plus **un senzor pentru fiecare SKU** (stare = stoc disponibil; atribute: stock, reserved, quarantine, stock_alert, barcode, position).

Excluderile se aplica la afisare, nu la sincronizare: dupa ce schimbi optiunile si repornesti add-on-ul, efectul e imediat, fara sa mai ceri datele din Fulfilo. Un produs ascuns isi pierde senzorul din Home Assistant (devine „indisponibil"), iar la `hide_out_of_stock` produsul reapare cand revine in stoc.

## Endpoint-uri Fulfilo folosite
`GET /v1/products` (stock, reserved, quarantine, stock_alert) si `GET /v1/orders` (doar detectarea comenzilor noi). Ambele sunt doar de citire.

## De verificat la prima rulare
- **Paginarea.** Documentatia spune doar „Paginated set of …”. Codul presupune forma uzuala `{data, links, meta}` si accepta si lista simpla. Daca vezi mai putine produse decat ai, deschide `/api/status` si jurnalul add-on-ului.
- **Ce inseamna `stock` vs `reserved`.** Documentatia nu spune daca `stock` include deja rezervatul. Implicit disponibil = stoc − rezervat; daca valorile nu se potrivesc cu Fulfilo, pune `subtract_reserved: false`.
- **Stoc mic.** Un produs e „stoc mic” cand `stock_alert > 0` si disponibilul ≤ `stock_alert`; „epuizat” cand disponibilul e 0.

## eMAG (mai tarziu)
`fulfilo_stock/app/sinks/` are interfata `StockSink`; dupa fiecare reimprospatare reusita se apeleaza `push(products)` pentru sink-urile active. `emag.py` este doar un schelet. Inainte sa-l implementezi, verifica in Fulfilo daca magazinul eMAG nu are deja activat `sync_stock`.

## Dezvoltare locala
```bash
cd fulfilo_stock
python3 -m unittest tests.test_sync
FULFILO_TOKEN=... DATA_DIR=./data OPTIONS_PATH=./none PORT=8099 python3 -m app.main
```
Doar biblioteca standard Python, fara dependente.
