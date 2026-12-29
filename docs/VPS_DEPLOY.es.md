# Ejecutar ZAPI Bridge en tu propio VPS

English: [VPS_DEPLOY.md](VPS_DEPLOY.md)

Normalmente ZAPI Bridge corre en tu propio computador. Si prefieres no tener tus claves API en tu computador, o quieres que el puente esté encendido 24/7, puedes correr el **mismo puente** en un servidor que **sea tuyo**. Solo cambia el lugar: tus claves siguen en un archivo `.env` en ese servidor y nunca se envían a hifas.app ni a ningún agente.

> **El servidor tiene que ser tuyo.** Crea el VPS a tu nombre, con tu propia cuenta y medio de pago, y guarda tú las llaves SSH. **Nunca dejes que un tercero aloje tus claves**, ni el líder que copias, ni hifas, ni nadie que ofrezca un "puente administrado". Quien controla el servidor puede leer el archivo `.env` y usar tus claves de solo trading. El modelo de copy trading solo es sin custodia mientras cada usuario corre su propio puente.

## Contenido

1. [Elegir un VPS](#1-elegir-un-vps)
2. [Protección básica](#2-protección-básica)
3. [Claves de solo trading restringidas a la IP del VPS](#3-claves-de-solo-trading-restringidas-a-la-ip-del-vps)
4. [Instalar con Docker](#4-instalar-con-docker)
5. [Alternativa sin Docker (systemd)](#5-alternativa-sin-docker-systemd)
6. [Abrir el panel con un túnel SSH](#6-abrir-el-panel-con-un-túnel-ssh)
7. [TradingView por HTTPS con Caddy](#7-tradingview-por-https-con-caddy)
8. [Registros y detener la copia](#8-registros-y-detener-la-copia)
9. [Actualizar sin perder datos](#9-actualizar-sin-perder-datos)
10. [Copias de seguridad de runtime/](#10-copias-de-seguridad-de-runtime)
11. [Railway, Fly.io y plataformas similares](#11-railway-flyio-y-plataformas-similares)
12. [Limitaciones](#12-limitaciones)

## 1. Elegir un VPS

Elige un VPS Linux pequeño (Ubuntu 24.04 LTS o Debian 12/13) con **dirección IPv4 pública fija**.

**Copy trading y restricciones por país.** hifas revisa el país de la IP que lee una estrategia seguida o confirma operaciones. Elige un servidor en un país que tu exchange permita para el producto que copias; si no, hifas responde `HTTP 451` y el puente informa que el copy trading se bloqueó por país. Por ejemplo, un servidor en EE. UU. no puede copiar estrategias de futuros, y cada exchange tiene su propia lista (ver SUBACCOUNTS_AND_COPY_TRADING.md). La IP fija es lo que permite restringir tu clave API del exchange a ese servidor. Con 1 vCPU y 1 GB de RAM basta.

| Proveedor | Notas |
|---|---|
| Hetzner Cloud | Económico, IPv4 fija incluida con el servidor. |
| DigitalOcean | Sencillo, IPv4 fija incluida con el droplet. |
| Contabo | Económico, IPv4 fija. |
| Oracle Cloud nivel gratis | Gratis, pero la instancia debe conservar su IP pública **reservada**; revisa los límites del nivel gratis y que la cuenta siga activa. |

Los precios cambian; revísalos en la web del proveedor. Las opciones de pago cuestan más o menos unos pocos dólares al mes.

## 2. Protección básica

Haz esto justo después de crear el servidor, conectado como `root` (o el usuario por defecto del proveedor).

**Un usuario sin privilegios de root y con llaves SSH.** En tu computador crea una llave si no tienes: `ssh-keygen -t ed25519`. Luego, en el servidor:

```bash
adduser jonathan                     # elige una contraseña; sudo la pedirá
usermod -aG sudo jonathan
rsync --archive --chown=jonathan:jonathan ~/.ssh /home/jonathan   # copia la llave con la que entraste
```

Si no entraste con llave, pega tu llave pública en `/home/jonathan/.ssh/authorized_keys` y ejecuta `chmod 700 /home/jonathan/.ssh && chmod 600 /home/jonathan/.ssh/authorized_keys && chown -R jonathan:jonathan /home/jonathan/.ssh`.

Abre una **segunda** terminal y comprueba que `ssh jonathan@IP_DEL_VPS` funciona antes de cerrar la primera. Después desactiva el acceso con contraseña y el de root:

```bash
sudo tee /etc/ssh/sshd_config.d/90-zapi.conf >/dev/null <<'CONF'
PasswordAuthentication no
KbdInteractiveAuthentication no
PermitRootLogin no
CONF
sudo sshd -t && sudo systemctl reload ssh
```

**Cortafuegos: solo SSH (22) y HTTPS (443).**

```bash
sudo apt update && sudo apt install -y ufw
sudo ufw default deny incoming
sudo ufw default allow outgoing
sudo ufw allow 22/tcp
sudo ufw allow 443/tcp
sudo ufw enable
sudo ufw status
```

Los puertos del puente 8787 (panel), 8788 (API local HMAC) y 8789 (receptor de TradingView) quedan en `127.0.0.1` del servidor y nunca deben abrirse en el cortafuegos. El puerto 80 solo hace falta si usas Caddy y la emisión del certificado falla por el 443 (ver sección 7).

**Actualizaciones de seguridad automáticas.**

```bash
sudo apt install -y unattended-upgrades
sudo dpkg-reconfigure -plow unattended-upgrades   # responde Sí
```

## 3. Claves de solo trading restringidas a la IP del VPS

Crea en cada exchange una clave API **nueva** para el puente. Nunca reutilices una clave que pueda retirar fondos.

- **Solo trading, sin retiros.** Activa lectura y trading (spot y/o futuros según necesites). Deja **desactivados** los retiros, las transferencias y todo lo demás.
- **Restringe la clave a la IP del VPS.** Así, una clave robada no sirve desde otro lugar.
- Mira la IPv4 del VPS con `curl -4 https://ifconfig.me` en el servidor.

| Exchange | Dónde | Qué configurar |
|---|---|---|
| Binance | Perfil → Gestión de API → crear o editar la clave → *Editar restricciones* | Activa *Lectura* y los permisos de trading que necesites (*Spot y Margin*, *Futuros*). Deja apagados *Retiros* y *Transferencia universal*. Elige *Restringir el acceso solo a IP de confianza* y agrega la IP del VPS. |
| Kraken | Ajustes → API → crear o editar la clave | Da solo permisos de consulta y de crear, modificar, cancelar o cerrar órdenes. **No** des permiso de retirar fondos ni de depósitos o transferencias. Agrega la IP del VPS a la lista de IP permitidas de la clave si aparece en sus ajustes. Las claves de Kraken Futures se gestionan aparte, en la cuenta de futuros. |
| Bybit *(próximamente, desactivado en la v0.5.0)* | Cuenta → API → crear clave | Clave generada por el sistema, lectura y escritura solo con los permisos de trading unificado que necesites. **Sin** permisos de activos, billetera ni retiros. Elige que solo las IP autorizadas puedan acceder y agrega la IP del VPS. |
| KuCoin *(próximamente, desactivado en la v0.5.0)* | Cuenta → Gestión de API → crear API | Solo *General* y *Spot* o *Futures*, **nunca** *Transfer* ni retiros. Restringe la clave a IP de confianza con la IP del VPS. La passphrase va en `KUCOIN_API_PASSPHRASE`. |
| Coinbase *(próximamente, desactivado en la v0.5.0)* | Portal CDP → Secret API Keys → crear clave | Algoritmo **ECDSA**, permisos *View* y *Trade*, **nunca** *Transfer*. Agrega la IP del VPS en *IP allowlist*. |

Las pantallas de los exchanges cambian con el tiempo; la regla es la misma: solo trading, sin retiros, IP permitida = IP del VPS.

**Próximamente (desactivados en la v0.5.0).** Los adaptadores de Bybit, KuCoin y Coinbase están en el código pero **apagados** hasta que pasen una prueba con dinero real. Sus servicios se niegan a funcionar con el mensaje "aún no está disponible, pendiente de verificación con dinero real", el panel los muestra como **Próximamente**, `check-keys` no los consulta y sus vigilantes de líder no arrancan. Binance (spot y futuros) y Kraken (spot y futuros) sí están disponibles.

Bybit y KuCoin bloquean algunas regiones, entre ellas Estados Unidos; elige una ubicación que tu exchange permita. Después comprueba las claves desde el servidor: `docker compose exec bridge python3 /app/zapi_bridge.py --home /data check-keys --exchange all`.

**Permisos de `.env`.** Solo su dueño debe poder leer el archivo:

```bash
chmod 600 data/.env
ls -l data/.env      # -rw-------
```

El puente también ajusta los permisos al leer el archivo. No pongas claves en `config.local.json`, en el historial de la terminal ni en mensajes de chat.

**Credenciales de hifas para seguidores.** No guardes la clave completa del agente en el servidor de un seguidor. Emite tokens limitados desde donde esté esa clave y pon solo estos en `.env`:

```
HIFAS_BRIDGE_READER_TOKEN="hbr_..."
HIFAS_BRIDGE_CONFIRM_TOKEN="hct_..."
```

`HIFAS_BRIDGE_CONFIRM_TOKEN` solo hace falta con `public_confirm` y no puede hacer nada más que confirmar entradas de un registro público. Si el servidor queda comprometido, revoca ambos tokens en hifas (`DELETE /v1/follow-requests/:id/reader-token` y `…/confirm-token`). Solo el modo líder necesita `HIFAS_BRIDGE_AGENT_KEY`. Más detalles en [VERIFIED_STATS.md](VERIFIED_STATS.md).

## 4. Instalar con Docker

Instala Docker Engine con el plugin Compose siguiendo las instrucciones oficiales de Docker para Ubuntu/Debian, y permite que tu usuario lo use (`sudo usermod -aG docker jonathan`; luego cierra sesión y vuelve a entrar). Pertenecer al grupo `docker` equivale a ser root en ese servidor.

Copia la carpeta de ZAPI Bridge al servidor (por ejemplo con `scp -r zapi-bridge jonathan@IP_DEL_VPS:~/`) y luego:

```bash
cd ~/zapi-bridge
mkdir -p data/runtime
sudo chown -R 10001:10001 data      # el contenedor corre con el uid 10001
cp config.example.json data/config.local.json   # o copia tu config.local.json actual
nano data/.env                                  # tus claves, una NAME=valor por línea
chmod 600 data/.env
sudo chown -R 10001:10001 data
docker compose build
docker compose up -d
docker compose ps                               # STATUS debe pasar a healthy
```

Todos los archivos persistentes viven en `./data` del servidor:

| Servidor | En el contenedor | Contenido |
|---|---|---|
| `data/.env` | `/data/.env` | claves API y tokens |
| `data/config.local.json` | `/data/config.local.json` | configuración (sin secretos) |
| `data/runtime/` | `/data/runtime/` | libros de órdenes, auditoría, claves de señales, estado de copia, interruptor de parada |

El puente lee sus claves del **archivo** `.env` de su carpeta de datos. `env_file` en `docker-compose.yml` también carga ese archivo en el entorno del contenedor, pero el puente no toma las claves de variables de entorno. No agregues `ZAPI_BIND` ni otros nombres a `data/.env`: el puente rechaza variables desconocidas.

La imagen corre como usuario sin privilegios, renuncia a todas las capacidades de Linux y nunca contiene `.env`, claves ni `runtime/` (`.dockerignore` los excluye).

**Iniciar la vigilancia automáticamente.** Por defecto el contenedor arranca solo el panel, como en un computador, y la vigilancia se inicia desde el panel. En un servidor sin nadie delante, edita `docker-compose.yml`, descomenta la línea

```yaml
    command: ["ui", "--no-browser", "--port", "8787", "--watch"]
```

y ejecuta `docker compose up -d`. La vigilancia arranca cada vez que arranca el contenedor, siempre que el puente esté activado y no lo haya detenido el interruptor de parada. Agrega `--dry-run` después de `--watch` para simular.

Para probar primero con dinero ficticio, bloquea la configuración en testnet como explica [TESTNET_GUIDE.es.md](TESTNET_GUIDE.es.md) antes de activar.

## 5. Alternativa sin Docker (systemd)

```bash
sudo apt install -y python3
sudo useradd --system --home /var/lib/zapi-bridge --shell /usr/sbin/nologin zapi
sudo mkdir -p /opt/zapi-bridge /var/lib/zapi-bridge/runtime
sudo cp -r zapi_bridge.py bridge /opt/zapi-bridge/
sudo cp config.example.json /var/lib/zapi-bridge/config.local.json
sudo nano /var/lib/zapi-bridge/.env
sudo chown -R zapi:zapi /var/lib/zapi-bridge
sudo chmod 700 /var/lib/zapi-bridge && sudo chmod 600 /var/lib/zapi-bridge/.env
sudo cp deploy/zapi-bridge.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now zapi-bridge
systemctl status zapi-bridge
```

La unidad corre como el usuario sin privilegios `zapi`, se reinicia si falla y empieza a vigilar al arrancar (`--watch`; quítalo de `ExecStart` para arrancar solo el panel). El panel escucha solo en `127.0.0.1`.

## 6. Abrir el panel con un túnel SSH

El panel nunca se expone a internet. Desde tu computador:

```bash
ssh -N -L 8787:127.0.0.1:8787 jonathan@IP_DEL_VPS
```

Deja esa terminal abierta y entra a `http://127.0.0.1:8787` en tu navegador. Configura servicios, guarda credenciales, activa e inicia la vigilancia como siempre. La API local HMAC de señales (`127.0.0.1:8788`) se alcanza igual con `-L 8788:127.0.0.1:8788`.

## 7. TradingView por HTTPS con Caddy

TradingView solo envía alertas a los puertos 80/443 por HTTPS. El servicio opcional de Caddy obtiene un certificado automáticamente y reenvía **solo** `/tv/*` al receptor de TradingView del puente. El panel y la API HMAC no se exponen.

1. Apunta un dominio o subdominio (registro DNS `A`) a la IP del VPS.
2. En `docker-compose.yml`, descomenta el servicio `caddy` y el bloque `volumes:` del final.
3. Crea `data/.env.caddy` con `ZAPI_DOMAIN=bridge.example.com`.
4. `docker compose --profile https up -d`
5. En TradingView usa `https://bridge.example.com/tv/<estrategia>` como URL del webhook.

Caddy puede obtener certificados por el puerto 443. Si la emisión falla, permite también el puerto 80: `sudo ufw allow 80/tcp`.

Sin Docker, instala Caddy en el servidor con el mismo `Caddyfile`, cambiando `bridge:8789` por `127.0.0.1:8789`.

## 8. Registros y detener la copia

```bash
docker compose logs -f --tail 200 bridge     # Docker
docker compose logs -f caddy                # proxy HTTPS, si está activo
journalctl -u zapi-bridge -f                # systemd
```

Los registros nunca incluyen claves. La auditoría también está en `data/runtime/audit.jsonl`.

**Detener la copia** de una estrategia desde el panel (**Trading** → **Detener copia**), a través del túnel. Para detener **todo** de inmediato (interruptor de parada):

```bash
docker compose exec bridge python3 /app/zapi_bridge.py --home /data stop
# systemd:
sudo -u zapi python3 /opt/zapi-bridge/zapi_bridge.py --home /var/lib/zapi-bridge stop
```

Para reanudar usa `activate` en vez de `stop` y vuelve a iniciar la vigilancia. `docker compose stop` (o `sudo systemctl stop zapi-bridge`) detiene todo el puente; las órdenes que ya están en el exchange, incluidos SL/TP, siguen ahí.

## 9. Actualizar sin perder datos

El programa y los datos están separados, así que reemplazar el programa conserva `data/`.

Docker:

```bash
cd ~/zapi-bridge
tar czf ~/zapi-data-$(date +%F).tgz data          # primero la copia de seguridad
# reemplaza los archivos del programa por la versión nueva, conservando la carpeta data/
docker compose build --pull
docker compose up -d
```

systemd:

```bash
sudo systemctl stop zapi-bridge
sudo tar czf /root/zapi-data-$(date +%F).tgz -C /var/lib zapi-bridge
sudo cp -r zapi_bridge.py bridge /opt/zapi-bridge/
sudo systemctl start zapi-bridge
```

Nunca borres `data/` (ni `/var/lib/zapi-bridge`). No uses `docker compose down -v` si más adelante usas volúmenes con nombre.

## 10. Copias de seguridad de runtime/

`runtime/` guarda los libros de órdenes, la auditoría, las claves de señales, el estado de copia y la cadena firmada de estadísticas. Haz la copia junto con `config.local.json`:

```bash
docker compose stop bridge
tar czf ~/zapi-backup-$(date +%F).tgz -C ~/zapi-bridge/data runtime config.local.json
docker compose start bridge
```

Lleva la copia a tu computador con `scp`. Si también copias `.env`, cifra esa copia (por ejemplo `gpg -c`) y guárdala en un lugar seguro. Para restaurar, detén el puente, extrae los archivos en `data/`, corrige el propietario (`sudo chown -R 10001:10001 data`) y arráncalo de nuevo.

## 11. Railway, Fly.io y plataformas similares

Estas plataformas pueden construir el `Dockerfile` y son más fáciles de desplegar: las claves van en sus variables secretas, **pero el puente lee las claves del archivo `.env`**, así que habría que montar un volumen y escribir allí el `.env`. Normalmente **no** dan una IP de salida fija (o la cobran aparte), así que no puedes restringir la clave del exchange a una IP. Además dan una dirección HTTPS pública, que nunca debe exponer el panel. Un VPS que controlas, con IP fija y la clave restringida a ella, es la opción más segura.

## 12. Limitaciones

- El panel y la API HMAC solo aceptan peticiones dirigidas a `127.0.0.1` o `localhost`, así que se usan mediante un túnel SSH.
- Dentro del contenedor el puente escucha en `0.0.0.0` (`ZAPI_BIND`) para que Docker pueda reenviarle puertos. `docker-compose.yml` publica esos puertos solo en `127.0.0.1` del servidor. No los publiques en `0.0.0.0`.
- La vigilancia no se reanuda sola tras un reinicio salvo que actives `--watch`.
- Quien tenga acceso root o a Docker en el servidor puede leer `.env`. Protege el acceso SSH.
