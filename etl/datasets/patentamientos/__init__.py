"""Patentamientos 0km: inscripciones iniciales mensuales del mercado 4W, formato long.

Fuente distinta de `automotriz` (ADEFA = producción/ventas/expo de fábrica): acá son
**registraciones** (patentamientos 0km). El código lee los microdatos abiertos de la DNRPA; la
base tiene el "Informe de Mercado 4W" de SIOMAA hasta la recarga pendiente (ver README). Se guarda una serie por segmento del
mercado (autos, comerciales, total, ...), cada una desestacionalizable con X-13. Modelo long:
una fila por (serie, date, estado).
"""
