# Prueba real con monto bajo

> **Próximamente (desactivados en la v0.5.0).** Los adaptadores de Bybit, KuCoin y Coinbase están en el código pero **apagados** hasta que pasen una prueba con dinero real. Sus servicios se niegan a funcionar con el mensaje "aún no está disponible, pendiente de verificación con dinero real", el panel los muestra como **Próximamente**, `check-keys` no los consulta y sus vigilantes de líder no arrancan. Binance (spot y futuros) y Kraken (spot y futuros) sí están disponibles. Esta guía es para los mantenedores cuando hagan esa prueba; con la versión publicada, `check-keys` y los servicios de estos exchanges responden que aún no están disponibles.

Los adaptadores de Bybit, KuCoin y Coinbase solo se han probado con respuestas simuladas. Haz esta prueba en un exchange a la vez y quédate mirando la cuenta.

1. **Prepara la cuenta.** Deja poco saldo (unos 30 USD) en una subcuenta o portafolio aparte. Usa claves solo de lectura y trading, sin retiros ni transferencias. En futuros activa el modo One-way. Guarda las claves en la pestaña **Exchanges** o en `.env` (`BYBIT_API_KEY`, `BYBIT_API_SECRET`, `KUCOIN_API_KEY`, `KUCOIN_API_SECRET`, `KUCOIN_API_PASSPHRASE`, `COINBASE_API_KEY`, `COINBASE_API_SECRET`).
2. **Comprueba las claves.** Este comando solo lee y no coloca órdenes:
   ```
   python zapi_bridge.py check-keys --exchange all
   ```
   También acepta `bybit`, `kucoin` o `coinbase`. Si aparece **PELIGRO**, borra esa clave y crea otra sin permiso de retiro ni transferencia. Corrige los avisos antes de seguir.
3. **Pon límites estrictos** en `config.local.json` (o en el panel): un solo par, solo órdenes de mercado, tope bajo y apalancamiento 1.
   ```json
   "servicio_bybit_futures": {"adapter": "bybit_futures", "allowed_symbols": ["ETHUSDT"],
     "allowed_sides": ["BUY", "SELL"], "allowed_order_types": ["MARKET"],
     "max_notional_usdt": 20, "max_leverage": 1, "allow_reduce_only": true, "test_mode": true}
   ```
   En spot quita `max_leverage` y `allow_reduce_only` y usa un tope de 10. En Coinbase usa `ETHUSD` o `ETHUSDC`.
4. **Ensaya con `test_mode: true`.** Crea la orden en **Trading** con una cantidad fija y un stop loss cerca de 2 % por debajo del precio, por ejemplo `{"symbol":"ETHUSDT","side":"BUY","type":"MARKET","quantity":"0.01","stop_loss":"1500"}`. Usa la cantidad mínima del exchange: en futuros de ETH suele ser 0.01 ETH; en spot, algo más de 6 USD. Cierra la operación simulada.
5. **Haz la orden real.** Cambia a `test_mode: false`, publica una orden nueva y ejecuta el puente. Revisa en la web del exchange que la posición y el stop loss existen con el tamaño y el precio correctos.
6. **Cierra desde el puente** con `{"action":"close","symbol":"ETHUSDT","close_pct":100}` y confirma que no quedan posición ni órdenes abiertas.
7. **Si algo no coincide,** cierra la posición a mano en el exchange, pulsa **Parar** y vuelve a `test_mode: true`.

Repite con cada exchange. Prueba después un take profit, una entrada límite y la copia entre líder y seguidor, siempre con montos bajos.

Detalles técnicos: [BYBIT_KUCOIN_COINBASE.md](BYBIT_KUCOIN_COINBASE.md).
