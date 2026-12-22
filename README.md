# PriceHunter · Radar y Arbitraje Gunpla (Japón ↔ Argentina)

**PriceHunter** es un servicio Linux instalable mediante paquete `.deb` (`systemd`) con plataforma web integrada. Relevá 2–3 veces por día tiendas japonesas y argentinas de model kits (Gunpla y líneas Bandai), calculá el **costo real puesto en Argentina (Landed Cost)**, filtrá ruido/bootlegs/kits armados con **Google AI Studio (Gemini gratuito)**, guardá el historial de precios en SQLite y dispará alertas multicanal.

## Características principales

- **Watchlist pre-cargada con 7 casos testigo reales** (RG MSN-04FF Sazabi Fukuoka, RG Tallgeese EW, HGCE Immortal Justice, HGUC Sinanju Stein Narrative, RG Gundam Epyon, RG MSN-04 Sazabi Estándar y RG God Gundam), 100% editable desde la web.
- **Tiendas japonesas e internacionales**: Suruga-ya JP, Suruga-ya Internacional (EN / Free Shipping), Mercari Japan (con detección de **Mercari Shops oficiales** como Mandarake/Suruga-ya y generación de link directo a proxy **JPFans**, Buyee o ZenMarket), JDirectItems Shopping, Mandarake, Amazon Japan y HobbyLink Japan (HLJ).
- **Tiendas argentinas**: Mercado Libre AR, Gunpla Argentina (`gunpla.com.ar`), Gundam Store Argentina, Toyz Company, Gemu, Blinktrashh, Yokai Anime, Kinderland y Crossover Comics — todas activables/desactivables con un tilde desde la web, más soporte para sumar cualquier nueva tienda **Tiendanube, WooCommerce, Shopify o JSON-LD/Wix** pegando su URL.
- **Calculadora de Costo Puesto en Argentina (Landed Cost)**: obtiene cotizaciones reales (`JPY/USD` + `USD/ARS` MEP, Tarjeta y Oficial) y estima proxy, envío doméstico JP, envío internacional (consolidado o individual por tamaño de caja) y aduana/Correo Argentino.
- **4 reglas automáticas de arbitraje**:
  1. **Liquidación vs. MSRP** (ej. kits muy por debajo de su precio oficial Bandai).
  2. **Arbitraje entre plataformas JP** (ej. JDirectItems o Suruga-ya mucho más baratos que la mediana de Mercari).
  3. **Conviene comprar Local AR** (detecta automáticamente cuándo una tienda argentina le gana al costo importado).
  4. **Oportunidad JP vs. Mercado AR / Mínimo histórico**.
- **IA opcional con Google AI Studio (Free Tier)**: usa el SDK oficial `google-genai` con `gemini-4-hydrogen` (o `gemini-3.5-flash-lite`), clasifica en lotes, cachea resultados en SQLite para no desperdiciar cuota y funciona con fallback heurístico si no cargás API key.
- **Alertas multicanal configurables desde la web**: **Discord Webhook**, **Telegram Bot**, **ntfy.sh**, **Webhook JSON** y **Email SMTP**, cada uno con botón de prueba en vivo.

---

## Instalación en Debian 12 / Ubuntu (`amd64`)

### 1. Generar el paquete `.deb`

Directamente en el servidor **Debian 12** (`amd64`, Python 3.11 del sistema):
```bash
sudo apt update && sudo apt install -y python3-venv python3-dev dpkg-dev build-essential libxml2-dev libxslt1-dev
chmod +x packaging/deb/build_deb.sh
sudo ./packaging/deb/build_deb.sh
```

O con Docker (desde Windows, macOS o Linux):
```bash
# Para Debian 12 (Bookworm, default):
docker build -f packaging/deb/Dockerfile.deb --target export --output type=local,dest=./dist .

# Para Ubuntu 24.04:
docker build --build-arg BASE_IMAGE=ubuntu:24.04 -f packaging/deb/Dockerfile.deb --target export --output type=local,dest=./dist .
```

### 2. Instalar y correr como servicio `systemd`

```bash
sudo apt install ./dist/pricehunter_0.1.0_amd64.deb
sudo systemctl status pricehunter
```

### 3. (Opcional) Migrar tu base de datos local (`pricehunter.db`)

Si ya configuraste tu Watchlist, API keys (Gemini / SerpApi), Discord e historial de precios en Windows, descargá el respaldo desde **Configuración → `Backup BD (.db)`** y copialo al servidor:
```bash
sudo systemctl stop pricehunter
sudo cp pricehunter-backup-*.db /var/lib/pricehunter/pricehunter.db
sudo rm -f /var/lib/pricehunter/pricehunter.db-wal /var/lib/pricehunter/pricehunter.db-shm
sudo chown pricehunter:pricehunter /var/lib/pricehunter/pricehunter.db
sudo chmod 640 /var/lib/pricehunter/pricehunter.db
sudo systemctl start pricehunter
```

- **Plataforma Web**: `http://<ip-del-servidor>:8765`
- **Base de datos SQLite**: `/var/lib/pricehunter/pricehunter.db`
- **Configuración del servicio**: `/etc/pricehunter/pricehunter.env`
- **Ver logs en vivo**:
  ```bash
  journalctl -u pricehunter -f
  ```
- **Ejecutar un escaneo manual desde consola**:
  ```bash
  sudo -u pricehunter PRICEHUNTER_DATA_DIR=/var/lib/pricehunter pricehunter scan
  ```

---

## Ejecución local para desarrollo (Windows / Linux)

```bash
python -m venv .venv
# Windows:
.venv\Scripts\activate
# Linux:
source .venv/bin/activate

pip install -e ".[dev]"
pricehunter serve --port 8765
```

Abrir `http://localhost:8765`.

## Tests

```bash
pytest -v
```
