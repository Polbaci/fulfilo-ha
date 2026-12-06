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

## Endpoint-uri folosite
**Fulfilo:** `GET /v1/products` (stock, reserved, quarantine, stock_alert) si `GET /v1/orders` (doar detectarea comenzilor noi), ambele doar de citire.
**eMAG (doar daca activezi sincronizarea):** `POST /product_offer/read` (citire oferte) si `POST /offer/save` (actualizare stoc).

## De verificat la prima rulare
- **Paginarea.** Documentatia spune doar „Paginated set of …”. Codul presupune forma uzuala `{data, links, meta}` si accepta si lista simpla. Daca vezi mai putine produse decat ai, deschide `/api/status` si jurnalul add-on-ului.
- **Ce inseamna `stock` vs `reserved`.** Documentatia nu spune daca `stock` include deja rezervatul. Implicit disponibil = stoc − rezervat; daca valorile nu se potrivesc cu Fulfilo, pune `subtract_reserved: false`.
- **Stoc mic.** Un produs e „stoc mic” cand `stock_alert > 0` si disponibilul ≤ `stock_alert`; „epuizat” cand disponibilul e 0.

## Sincronizare stoc Fulfilo → eMAG (v0.3.0)

Add-on-ul poate trimite stocul din Fulfilo in ofertele tale eMAG, **dupa SKU**. Este oprita implicit, iar la prima pornire lucreaza in **mod simulare**: calculeaza si arata ce ar trimite, fara sa scrie nimic in eMAG.

**Cum se potrivesc produsele:** SKU-ul din Fulfilo trebuie sa fie egal cu `part_number` al ofertei din eMAG (litere mari/mici nu conteaza). Produsele fara pereche in eMAG sunt ignorate si apar in lista „Fara pereche" din pagina add-on-ului; nu se creeaza oferte noi. Daca un SKU difera, il legi manual cu `emag_sku_overrides`, ex. `MI-AF-400-STC=123456` (id-ul ofertei din eMAG, cel pe care il folosesti ca „id intern produs").

**Ce se trimite:** stocul disponibil din pagina (stoc − rezervat daca `subtract_reserved`) minus `emag_stock_buffer`, intre 0 si 65535. SKU-urile din `exclude_skus` nu se trimit. Produsele epuizate se trimit cu 0 (`hide_out_of_stock` nu are efect aici).

**Cand:** dupa fiecare reimprospatare a stocului din Fulfilo (comanda noua sau zilnic), doar pentru ce s-a schimbat fata de ultima valoare trimisa. Daca o trimitere esueaza (retea, limita de cereri, eroare eMAG), reincearca la 10 minute. Butonul **Sincronizeaza tot cu eMAG** din pagina add-on-ului compara toate SKU-urile cu stocul real din eMAG si trimite diferentele.

**De ce doar schimbarile:** o comanda primita pe eMAG scade stocul acolo. Daca Fulfilo nu are inca acea comanda, ar trimite valoarea veche si ai putea vinde de doua ori aceeasi bucata. De aceea nu suprascriem un stoc din eMAG doar pentru ca difera; trimitem cand se schimba valoarea din Fulfilo.

### Activare, pas cu pas
1. In contul eMAG Marketplace creeaza un utilizator cu drept de API si **adauga IP-ul public al retelei tale in lista de IP-uri permise**. eMAG accepta apeluri doar de la IP-uri inregistrate; daca IP-ul tau public se schimba (nu e fix), apelurile vor primi 401/403 pana il actualizezi.
2. In configurarea add-on-ului completeaza `emag_username` si `emag_password`, pune `emag_enabled: true`, lasa `emag_dry_run: true`, salveaza si reporneste.
3. Deschide pagina add-on-ului, sectiunea **Sincronizare eMAG**: verifica „potrivite dupa SKU”, lista „Fara pereche” si tabelul „Stoc de trimis”.
4. Cand planul e corect, pune `emag_dry_run: false` si reporneste. Prima rulare trimite diferentele.

| Optiune | Implicit | Rol |
|---|---|---|
| `emag_enabled` | false | Porneste sincronizarea |
| `emag_dry_run` | true | Doar arata planul, nu scrie in eMAG |
| `emag_base_url` | `https://marketplace-api.emag.ro/api-3` | RO; pentru BG/HU foloseste domeniul `.bg` / `.hu` |
| `emag_username`, `emag_password` | – | Credentialele API eMAG (raman doar in configurarea add-on-ului) |
| `emag_warehouse_id` | 1 | Depozitul eMAG; 1 daca ai un singur depozit |
| `emag_stock_buffer` | 0 | Bucati pastrate pe loc, scazute din stocul trimis |
| `emag_sku_overrides` | `[]` | Legaturi manuale `SKU=ID_OFERTA` |

### Limite
- Functioneaza pentru oferte livrate de tine; la ofertele „Fulfilled by eMAG" stocul il gestioneaza eMAG.
- Ofertele cu status „End of Life” sunt sarite.
- Respecta limitele eMAG: cel mult 3 cereri/secunda si 50 de oferte per cerere.
- Daca Fulfilo are deja activata sincronizarea cu eMAG pentru aceleasi produse, nu porni si sincronizarea asta, ca sa nu scrie doua sisteme acelasi stoc.

## Dezvoltare locala
```bash
cd fulfilo_stock
python3 -m unittest tests.test_sync
FULFILO_TOKEN=... DATA_DIR=./data OPTIONS_PATH=./none PORT=8099 python3 -m app.main
```
Doar biblioteca standard Python, fara dependente.

## Alerta IP eMAG (v0.4.0)
Setezi `emag_allowed_ip` = IP-ul pe care l-ai permis in eMAG (daca il lasi gol, referinta e primul IP vazut). La fiecare
`ip_check_minutes` (implicit 10) add-on-ul afla IP-ul public; daca e la fel, nu se intampla nimic, iar cand difera
**nu se face nicio cerere catre eMAG**: apare un banner rosu in add-on si `binary_sensor.fulfilo_emag_problem` devine on
(plus `sensor.fulfilo_public_ip`). Adauga noul IP: Contul meu > Detalii tehnice > Adauga IP nou.

## Protectie la zero (v0.5.0)
Daca mai mult de `emag_zero_guard` produse (implicit 2) ar trece deodata pe 0 in eMAG din stoc pozitiv, zerourile NU se
trimit (probabil Fulfilo a raspuns gol/gresit), restul modificarilor merg normal. Se vede in pagina add-on-ului si in
`binary_sensor.fulfilo_emag_zero_guard`. Daca zerourile sunt reale, apasa „Sincronizeaza tot cu eMAG" si confirma.

## Comenzi eMAG → Fulfilo (v0.6.0, manual)
Pagina add-on-ului are sectiunea **Comenzi eMAG → Fulfilo**. Tu generezi AWB-ul si dai „procesare" in eMAG; apoi apesi
„Incarca comenzile" (ultimele `orders_days`, implicit 2). Pentru fiecare comanda: **Previzualizeaza** arata exact ce se trimite,
**Importa** creeaza comanda in Fulfilo (`POST /v1/orders`) cu datele clientului, produsele (SKU = `part_number` din eMAG),
AWB-ul NU se trimite (il atasezi tu manual in Fulfilo dupa creare; se trimite doar daca eMAG il ofera prin API) si `order_shop_id` = id-ul comenzii eMAG.
Nimic nu se scrie in eMAG. Protectii: o comanda importata o data nu se mai creeaza (memorat local si verificat in Fulfilo dupa
`order_shop_id`); importul e blocat daca lipsesc AWB, telefon/adresa sau SKU-ul nu exista in Fulfilo.

Optiuni: `fulfilo_shop_id` (uuid-ul magazinului eMAG din Fulfilo; daca ai un singur magazin se alege singur),
`fulfilo_order_status` (`pre-confirmed` implicit; `confirmed` porneste direct procesarea in Fulfilo), `orders_days`.

## AWB generat din add-on (v0.7.0)
Butonul **Genereaza AWB + importa** emite un AWB REAL in eMAG (`POST /awb/save`; curierul e anuntat), asteapta numarul si
descarca PDF-ul (`awb/read_pdf`), apoi creeaza comanda in Fulfilo cu `custom_awb` + `custom_awb_number`. AWB-ul se emite o
singura data per comanda (se memoreaza inainte de import; daca importul esueaza, la reincercare se reia acelasi AWB).
Doar pentru comenzi „in lucru" si **fara ramburs** (suma de incasat nu se calculeaza automat); colet: 1, greutate `awb_weight_kg`.
Expeditorul se configureaza cu `awb_sender_*` (adresele tale eMAG: `/api/awb/context`); `awb_courier_account_id` optional
(contul de curier, tot din `/api/awb/context`). Previzualizarea arata cererea de AWB fara sa o trimita.

## AWB si crearea comenzii in Fulfilo (v0.8.0)
In Fulfilo, AWB-ul (fisier + numar) se poate da **doar la crearea comenzii**: `PATCH /v1/orders/{id}` nu are campuri de AWB.
Comenzile se creeaza **numai cu AWB** (optiunea fara AWB a fost scoasa, si din interfata si din server). Pagina add-on-ului ofera doua variante la import: **cu AWB-ul tau** (numar + PDF generate manual in eMAG, completate
deasupra tabelului) sau **Genereaza AWB + importa** (AWB emis prin API). Pentru o comanda deja creata fara AWB:
**Inlocuieste in Fulfilo** o anuleaza (`status: cancelled`) si o recreeaza cu AWB-ul ales.
