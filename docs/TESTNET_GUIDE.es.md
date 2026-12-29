# Guía de testnet: primeras pruebas con dinero ficticio

English: [TESTNET_GUIDE.md](TESTNET_GUIDE.md)

Para hacer estas pruebas en tu propio VPS en vez de en tu computador, prepara primero el servidor con [VPS_DEPLOY.es.md](VPS_DEPLOY.es.md), mantén `"testnet"` activado y abre el panel con el túnel SSH.

El puente solo se ha probado contra exchanges simulados. Haz esta guía antes de usar dinero real.

## Entornos disponibles

| Exchange | Perfil `testnet` | REST | WebSocket del vigilante |
|---|---|---|---|
| Binance Futuros | `testnet` (por defecto) | `https://testnet.binancefuture.com` | `wss://fstream.binancefuture.com/ws/<listenKey>` |
| Binance Futuros | `demo` (recomendado) | `https://demo-fapi.binance.com` | `wss://demo-fstream.binance.com/private/ws` |
| Binance Spot | `testnet` (por defecto) | `https://testnet.binance.vision` | `wss://ws-api.testnet.binance.vision/ws-api/v3` |
| Binance Spot | `demo` | `https://demo-api.binance.com` | `wss://demo-ws-api.binance.com/ws-api/v3` |
| Kraken Futuros | `demo` (por defecto) | `https://demo-futures.kraken.com` | `wss://demo-futures.kraken.com/ws/v1` |
| Kraken Futuros | `validate` | `https://futures.kraken.com`, solo validación | solo lectura |
| Kraken Spot | `validate` | `https://api.kraken.com`, solo `validate=true` | solo lectura |
| Bybit Spot y Futuros *(próximamente, desactivado)* | `testnet` (por defecto) | `https://api-testnet.bybit.com` | `wss://stream-testnet.bybit.com/v5/private` |
| Bybit Spot y Futuros *(próximamente, desactivado)* | `demo` | `https://api-demo.bybit.com` | `wss://stream-demo.bybit.com/v5/private` |
| KuCoin Spot y Futuros *(próximamente, desactivado)* | `validate` | producción, solo endpoints `/test` | solo lectura |
| Coinbase Spot *(próximamente, desactivado)* | `validate` | producción, solo `/orders/preview` | solo lectura |

- Binance trasladó su testnet de futuros a **Demo Trading**. La API antigua `testnet.binancefuture.com` todavía responde, pero la web redirige a `demo.binance.com` y Binance documenta ahora `demo-fapi.binance.com`.
- **Kraken cerró `demo-futures.kraken.com`.** El reemplazo es solo para clientes calificados, a través del equipo de API de Kraken. La opción se conserva, pero por ahora usa `validate`.
- Kraken Spot no tiene testnet. Kraken valida las órdenes y nunca las coloca.

Son dos interruptores distintos: `testnet` decide **a dónde** van las órdenes y `test_mode` decide **si** se colocan. Para un ensayo completo usa `testnet` activo y `test_mode: false`.

## 1. Prepara

- Dos agentes de hifas en la misma organización, con la herramienta HEL 5.0.0 autorizada. El líder necesita su clave de agente; un token `hbr_` no puede publicar.
- Dos cuentas separadas de Binance Demo (dos cuentas de Binance), una por lado. Dos claves de la misma cuenta no sirven: el seguidor rechaza un símbolo que ya tiene posición.
- En cada cuenta demo pon futuros en **modo unidireccional (one-way)** y crea una clave API HMAC en la gestión de API.
- Usa un nombre de estrategia nuevo. Los eventos se escriben en la organización real de hifas, así que comprueba que ningún puente real siga ese nombre.

## 2. Crea carpetas aparte

Ejecuta todo desde la carpeta descomprimida del puente. En Windows usa `py` en lugar de `python3`. Nunca reutilices tu carpeta real ni su `.env`.

```bash
mkdir test-leader test-follower
```

Guarda esto como `test-leader/config.local.json`, con tus identificadores de hifas:

```json
{
  "packaged": true,
  "organization_id": "org_...",
  "place_id": "pl_...",
  "tool_id": "ht_...",
  "tool_version": 1,
  "definition_hash": "...",
  "services": ["servicio_binance_futures", "servicio_test_copy"],
  "service_adapters": {
    "servicio_binance_futures": {
      "adapter": "binance_futures",
      "allowed_symbols": ["BTCUSDT"],
      "max_notional_usdt": 5000,
      "max_leverage": 5,
      "test_mode": true
    }
  },
  "max_writes_per_minute": 10,
  "max_writes_per_hour": 100,
  "watch_interval": 10,
  "agent_id": "ag_LEADER",
  "leader": {
    "strategies": {
      "servicio_test_copy": {
        "service": "servicio_binance_futures",
        "watch": true,
        "signals": ["api"],
        "default_risk_pct": 0.5,
        "stats_key": "servicio_test_stats"
      }
    }
  }
}
```

Y esto como `test-follower/config.local.json`:

```json
{
  "packaged": true,
  "organization_id": "org_...",
  "place_id": "pl_...",
  "tool_id": "ht_...",
  "tool_version": 1,
  "definition_hash": "...",
  "services": ["servicio_binance_futures", "servicio_test_copy"],
  "service_adapters": {
    "servicio_binance_futures": {
      "adapter": "binance_futures",
      "allowed_symbols": ["BTCUSDT"],
      "max_notional_usdt": 5000,
      "max_leverage": 5,
      "test_mode": true
    }
  },
  "max_writes_per_minute": 10,
  "max_writes_per_hour": 100,
  "watch_interval": 10,
  "agent_id": "ag_FOLLOWER",
  "copy_trading": {
    "leader_agent_id": "ag_LEADER",
    "strategies": {
      "servicio_test_copy": {
        "target_service": "servicio_binance_futures",
        "sizing_mode": "mirror_leader",
        "max_risk_pct": 2,
        "stats_key": "servicio_test_stats"
      }
    }
  }
}
```

Crea un `.env` en cada carpeta con las claves de ese lado:

```
HIFAS_BRIDGE_AGENT_KEY="..."
BINANCE_FUTURES_API_KEY="..."
BINANCE_FUTURES_API_SECRET="..."
```

## 3. Bloquea ambas carpetas en testnet

```bash
python3 zapi_bridge.py --home test-leader testnet enable --binance-futures demo --execute
python3 zapi_bridge.py --home test-follower testnet enable --binance-futures demo --execute
python3 zapi_bridge.py --home test-leader testnet check
python3 zapi_bridge.py --home test-follower testnet check
```

`--execute` apaga `test_mode` solo en servidores de prueba. Con el bloqueo activo, una URL de producción en `.env` se rechaza (`blocked_testnet`) y Kraken Spot no puede salir del modo validación. Sigue solo cuando `check` muestre `"ok": true`.

## 4. Arranca

Terminal 1, seguidor:

```bash
python3 zapi_bridge.py --home test-follower activate
python3 zapi_bridge.py --home test-follower watch --live
```

Terminal 2, panel del líder:

```bash
python3 zapi_bridge.py --home test-leader activate
python3 zapi_bridge.py --home test-leader ui --port 8790
```

En el panel, prueba la conexión en **Exchanges**. Luego inicia la vigilancia real desde el panel. En **Trading** la estrategia debe aparecer activa y "en tiempo real".

## 5. Operación manual

1. En el Binance Demo del líder abre un largo pequeño de BTCUSDT a mercado y añade SL y TP en menos de 10 segundos. Arriesga cerca de 0,5 % para que el tamaño quede por debajo de 5000 USDT.
2. En unos 15 segundos la cuenta del seguidor muestra la misma operación, proporcional a su capital, con SL y TP.
3. Acerca el SL al precio. El SL del seguidor se mueve.
4. Cierra la mitad y después el resto. El seguidor cierra y no quedan órdenes.

## 6. Señales

En **Trading → Modo líder** pulsa **Crear clave API**. Guarda esto como `signal_test.py`:

```python
import getpass, hashlib, hmac, json, sys, time, urllib.request, urllib.error, uuid

key = getpass.getpass("API key: ")
path, ts, nonce = "/v1/signals/servicio_test_copy", str(int(time.time())), uuid.uuid4().hex
body = sys.argv[1].encode()
mac = hmac.new(key.encode(), f"{ts}\n{nonce}\n{path}\n".encode() + body, hashlib.sha256).hexdigest()
req = urllib.request.Request("http://127.0.0.1:8788" + path, body,
                            {"X-ZAPI-Timestamp": ts, "X-ZAPI-Nonce": nonce, "X-ZAPI-Signature": mac})
try:
    print(urllib.request.urlopen(req).read().decode())
except urllib.error.HTTPError as e:
    print(e.code, e.read().decode())
```

Ajusta los precios al precio actual de BTC (SL cerca de 2 % abajo, TP cerca de 4 % arriba):

```bash
python3 signal_test.py "{\"symbol\":\"BTCUSDT\",\"side\":\"buy\",\"sl\":80000,\"tp\":120000}"
python3 signal_test.py "{\"symbol\":\"BTCUSDT\",\"action\":\"move_stop\",\"sl\":85000}"
python3 signal_test.py "{\"symbol\":\"BTCUSDT\",\"side\":\"close\"}"
```

La operación se abre en la cuenta del líder y luego en la del seguidor, una sola vez en cada una. Una señal sin `sl` se rechaza. Para probar TradingView, actívalo en el panel y sigue LEADER_AUTOMATION.md.

## 7. Revisa

- Cada decisión queda en `runtime/audit.jsonl` dentro de cada carpeta.
- **Ver historial firmado** muestra las operaciones como `testnet`, excluidas de las cifras.
- Ensayo público opcional: cambia `stats_key` por `"public_stats": true` en el líder (solo el fundador) y, tras la primera operación, pon en el seguidor `"public_stats_log"`, `"public_confirm": true` y `"public_confirm_testnet": true`. Ese registro es público y **permanente**, y ocupa uno de los 20 de la organización. Verifícalo con `python3 zapi_bridge.py stats plog_…`. Un seguidor con token `hbr_` necesita además `HIFAS_BRIDGE_CONFIRM_TOKEN` (ver VERIFIED_STATS.md).

## 8. Termina

Cierra todas las posiciones y luego:

```bash
python3 zapi_bridge.py --home test-leader stop
python3 zapi_bridge.py --home test-follower stop
```

Borra las claves API demo. No lleves esta configuración ni `runtime/` a la operación real.

## Otros exchanges

- **Binance Spot:** usa `servicio_binance` con `"adapter": "binance_spot"` (sin `max_leverage`), `BINANCE_API_KEY` / `BINANCE_API_SECRET` y `--binance-spot demo`. `testnet.binance.vision` no tiene pantalla de trading, así que la copia manual necesita `demo` u órdenes enviadas por API. Solo compras.
- **Kraken:** usa `servicio_kraken_spot` (`allowed_pairs`) o `servicio_kraken_futures` con `max_notional_usd`, y `--kraken-futures validate`. Usan claves reales contra producción, pero las órdenes solo se validan. Allí el vigilante lee operaciones reales, así que mantén a los seguidores en testnet.
- **Bybit, KuCoin, Coinbase (próximamente, desactivados en la v0.5.0):** usa `servicio_bybit_futures` y los demás servicios de `config.example.json`. `--bybit demo` elige Bybit Demo Trading. KuCoin no tiene sandbox y el de Coinbase es estático, así que solo validan.

## Problemas frecuentes

| Síntoma | Causa |
|---|---|
| `blocked_testnet` | `.env` apunta a producción. Usa una carpeta aparte. |
| `-2015` o clave inválida | Clave real o de otro entorno. |
| `blocked_risk` … máximo del servicio | Sube `max_notional_usdt` o baja el riesgo. |
| `skipped_below_min_notional` | BTCUSDT en futuros pide unos 100 USDT. Sube un poco el riesgo. |
| `blocked_foreign_position` | Cierra la posición existente o usa otra cuenta. |
| `skipped_no_stop` | Añade el SL en menos de 10 s o sube `group_window_s`. |
| `leader_entry_not_published` | Falló la entrada del propio líder; la línea anterior dice por qué. |
| HTTP 451 | Binance no está disponible desde tu región. |
