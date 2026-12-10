"""Patentamientos 0km: inscripciones iniciales mensuales del mercado 4W, formato long.

Fuente distinta de `automotriz` (ADEFA = producción/ventas/expo de fábrica): acá son
**registraciones** (patentamientos 0km), de la DNRPA: `total_mercado` del agregado de
inscripciones iniciales y el detalle de los microdatos abiertos (ver README *La fuente de
patentamientos*). Se guarda una serie por segmento del mercado (autos, comerciales, total, ...),
cada una desestacionalizable con X-13. Modelo long: una fila por (serie, date, estado).
"""
