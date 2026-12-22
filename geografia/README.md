# Georreferenciación y Servicios de Emergencia (`geografia`)

Identifica la jurisdicción policial de cada instalación (Plan Cuadrante), los servicios de emergencia cercanos y
genera el anexo para la Directiva de Funcionamiento (SPD). API bajo `/api/geography/`.

> Herramienta de apoyo documental: no garantiza la aprobación de una Directiva. Las distancias y tiempos son
> estimaciones de desplazamiento, no tiempos garantizados de respuesta. Referencia: Ley 21.659 y art. 92 del D.S. 209.

## Arquitectura

- **Sin PostGIS.** La base de producción (Render) es PostgreSQL sin GeoDjango. Las geometrías se guardan como
  GeoJSON (`JSONField`) con su caja envolvente en columnas indexadas. El filtro grueso se hace por bbox en SQL y el
  cálculo exacto (punto en polígono, límites, distancias) con **Shapely**. No requiere GDAL en el servidor.
- Cada polígono guarda una versión **simplificada (~20 m)** para dibujar y la **original** para los cálculos.
- Datos locales: el módulo **no consulta servicios del Estado en cada uso**. Solo se consulta a terceros bajo
  pedido explícito (geocodificación y rutas), con caché persistente (`ConsultaExterna`).

| Modelo | Equivalente en el requerimiento |
|---|---|
| `FuenteGeografica` | GeographicDataSource |
| `CuadrantePolicial` | PoliceQuadrant |
| `ServicioEmergencia` | EmergencyService |
| `PerfilEmergenciaInstalacion` | InstallationEmergencyProfile (1:1 con `instalacion.Instalacion`) |
| `AreaAdministrativa` | Regiones y comunas (DPA) |
| `CambioGeografico` | Auditoría, historial y restauración |
| `ConsultaExterna` | Caché de geocodificación y rutas |

Estados de verificación: `verificado`, `oficial` (importado desde fuente oficial), `pendiente`, `desactualizado`, `conflicto`.

## Fuentes (verificadas el 10-12-2026)

| Clave | Fuente | Fecha de los datos | Registros |
|---|---|---|---|
| `carabineros-cuadrantes` | Plan Cuadrante, Carabineros vía MINVU ArcGIS (capa 1). Ficha IDE Chile 35002 | Publicación 2018; `CUA_ANO` 2001–2017 | 1.071 |
| `carabineros-cuarteles` | Cuarteles de Carabineros, MINVU ArcGIS (capa 0). Ficha IDE Chile 35003 | Campo `HECHO` 2014 | 874 |
| `pdi-unidades` | PDI unidades operativas, MINVU ArcGIS | s/i | 156 |
| `bomberos-catastro-2025` | Catastro Nacional de Cuarteles de Bomberos 2025 (shapefile) | 2025 | 1.270 (1 sin coordenadas) |
| `minsal-establecimientos` | IDE MINSAL, `ESTABLECIMIENTOS_12062026_DES.zip` | 12-06-2026 | 1.501 de 5.295 (solo hospitales, clínicas, SAPU, SAR, SUR, CESFAM y los que MINSAL marca con urgencia) |
| `dpa-regiones` / `dpa-comunas` | División político-administrativa, MINVU ArcGIS (generalizada a ~10 m) | s/i | 16 / 345 |
| `osm-complementaria` | OpenStreetMap / Overpass (no oficial) | consulta del 10-12-2026, RM | 428 candidatos pendientes (827 omitidos por existir en fuente oficial) |

**Importante.** La fecha de actualización del servidor no acredita la vigencia de las delimitaciones policiales. Cada
cuadrante conserva su `CUA_ANO` y todos los atributos originales. Cuando Carabineros entregue una base vigente,
cárgala con `geo_importar_archivo --tipo cuadrantes` (SHP en ZIP, GeoJSON, KML o GeoPackage en WGS84).

**Sin fuente estructurada (carga por archivo):** SAMU, seguridad municipal y mutualidades. También los teléfonos
de cuarteles de Carabineros, PDI y Bomberos, que las fuentes no publican. Mientras falten se muestran como
«Pendiente de verificación»: nunca se inventan.

La región se recalcula con los límites comunales vigentes (DPA), porque las capas de Carabineros son anteriores a
la creación de Ñuble y la codifican como Biobío.

**carabineros.cl desde Render.** El sitio rechaza conexiones desde servidores fuera de Chile, como los de Render.
La fuente `carabineros-unidades` intenta en línea y, si falla, usa la copia `geografia/datos/carabineros_unidades.json`
(con su fecha de descarga, visible en la versión de la fuente). Para actualizarla, desde un equipo en Chile:
`python manage.py geo_copia_carabineros`. Luego se commitea el archivo.

## Reglas implementadas

- **Punto en polígono.** Estados `unico`, `limite` (toca más de un cuadrante a menos de ~15 m: se valida a mano) y
  `sin_cobertura`. Nunca se asigna el cuadrante más cercano a un punto que no está contenido en ninguno.
- **Unidad jurisdiccional ≠ cuartel más cercano.** La jurisdiccional se obtiene por el nombre de la unidad del
  cuadrante; la más cercana, por distancia. Si los cuadrantes candidatos de un límite comparten unidad, la
  jurisdicción se informa igual.
- **Urgencia médica:** solo cuando MINSAL lo informa en el campo `URGENCIA`. No se infiere por tipo de establecimiento.
- **Importaciones:** se descarga y valida todo antes de escribir; la escritura es transaccional. Si una fuente
  falla, se conserva la última versión válida. Lo que deja de venir queda `desactualizado` (no se borra). Un campo
  corregido a mano queda bloqueado: si la fuente trae otro valor, el registro pasa a `conflicto` hasta que un
  administrador decida (`admin/resolve-conflict/`). Si el archivo no cambió (hash SHA-256), no se reimporta.

## Endpoints (`/api/geography/`)

Lectura: cualquier usuario autenticado. Escritura: staff/superusuario o cargos administrador, gerente, subgerente,
coordinador de operaciones o controller.

| Método | Ruta | Uso |
|---|---|---|
| GET | `config/` | Centro inicial (-33.45, -70.65), radios (1, 3, 5, 10, 20 km), regiones, números nacionales, grupos |
| GET | `areas/?tipo=region\|comuna&region=13&geometria=1` | Límites (GeoJSON simplificado) |
| GET | `quadrants/?region=&comuna=&numero=&unidad=&bbox=` | Cuadrantes en GeoJSON simplificado (exige filtro; paginado) |
| GET/PATCH | `quadrants/{id}/` | Geometría completa y atributos originales / corrección manual |
| GET | `quadrants/locate/?lat=&lon=` | Cuadrante que contiene el punto |
| GET/POST | `emergency-services/?categoria=&region=&comuna=&bbox=&q=&urgencia=1` | Listado paginado / alta manual |
| GET/PATCH | `emergency-services/{id}/` | Detalle / corrección (auditada) |
| GET | `emergency-services/nearby/?lat=&lon=&radio=5&por_grupo=3` | Los 3 más cercanos por grupo |
| GET | `emergency-services/duplicates/?region=13` | Posibles duplicados (< 60 m) |
| GET | `geocode/?q=` | Dirección o «lat,lon» → candidatos (si es ambigua se devuelven varios) |
| GET | `route/?desde_lat=&desde_lon=&hasta_lat=&hasta_lon=` | Ruta vehicular bajo demanda + distancia lineal |
| GET/PATCH | `sources/`, `sources/{id}/` | Fuentes, estado de importación, URL y frecuencia |
| GET | `installations/` | Instalaciones con estado: sin ubicar, analizada o validada |
| GET | `installations/{id}/` | Ficha consolidada |
| POST | `installations/{id}/analyze/` | `{latitud, longitud, radio_km, direccion?, calcular_rutas?}` |
| POST | `installations/{id}/routes/` | `{servicios: [ids]}`: rutas bajo demanda, guardadas en la ficha |
| POST | `installations/{id}/validate/` | `{cuadrante?, servicios?: [{servicio, incluir}], mutualidad?, coordenadas_verificadas?, observaciones?}` |
| POST | `installations/{id}/apply-directiva/` | Lleva la ficha validada a los bloques 1 y 5 de la Directiva (como «sugerido») |
| POST | `reports/generate/` | `{instalacion, formato: pdf\|xlsx\|docx\|png\|geojson\|kml, servicios?: [ids]}` |
| GET | `summary/` | Conteos por región y categoría |
| POST | `admin/import/` | `{fuente, forzar?}` o multipart `{archivo, tipo: servicios\|cuadrantes, categoria, nombre_fuente, institucion, oficial, vigencia}` |
| POST | `admin/synchronize/` | Sincroniza las fuentes vencidas (o `{fuentes: [...]}`) |
| GET | `admin/history/?modelo=&objeto_id=` | Historial de cambios |
| POST | `admin/history/{id}/restore/` | Restaura una edición manual |
| GET | `admin/pending/` | Registros pendientes o en conflicto |
| POST | `admin/resolve-conflict/` | `{modelo, id, aceptar_fuente}` |

## Comandos

```bash
python manage.py migrate geografia
python manage.py geo_importar --todas                 # primera carga (unos 6 a 10 min; los límites DPA son lo más lento)
python manage.py geo_importar carabineros-cuadrantes --forzar
python manage.py geo_importar osm-complementaria --region 13   # opcional, nunca reemplaza datos oficiales
python manage.py geo_sincronizar [--dry-run]          # para el Cron Job: solo las fuentes vencidas
python manage.py geo_importar_archivo bases_samu.xlsx --categoria samu --nombre "Bases SAMU RM" --institucion "SAMU Metropolitano"
python manage.py geo_importar_archivo cuadrantes_2026.zip --tipo cuadrantes --nombre "Plan Cuadrante 2026" --vigencia "2026"
```

Columnas de la carga de servicios: `nombre, categoria, subcategoria, institucion, direccion, comuna, region, latitud,
longitud, telefono, horario, sitio_web, codigo, atencion_urgencia`.

## Variables de entorno (opcionales)

| Variable | Defecto | Nota |
|---|---|---|
| `GEO_USER_AGENT` | `INOUT-backend/1.0 (contacto@inout.cl)` | Identificación ante los servidores públicos |
| `GEO_HTTP_TIMEOUT` | `60` | Segundos por descarga |
| `GEOCODER_PROVIDER` / `GEOCODER_URL` / `GEOCODER_EMAIL` | `nominatim` / instancia pública / vacío | La instancia pública de Nominatim permite 1 consulta/s y no admite autocompletado: el módulo solo geocodifica al buscar |
| `ROUTING_URL` / `ROUTING_PROFILE` | `https://router.project-osrm.org` / `driving` | El servidor demo de OSRM no es para producción intensiva: conviene una instancia propia u otro proveedor compatible |

## Despliegue en Render

1. `pip install -r requirements.txt` (agrega `shapely`, `pyproj` 3.7.2 —Render usa Python 3.11— y `pyshp`, con wheels sin dependencias de sistema).
2. `python manage.py migrate`.
3. **No ejecutar las importaciones en la Shell del Web Service.** Comparten los 512 MB del plan Starter con el
   servidor web, y una importación llega a 600–800 MB: los cuadrantes rurales de Magallanes tienen más de 300 mil
   vértices. Usar un **Cron Job** aparte:
   - Command: `python manage.py migrate && python manage.py geo_sincronizar` (aplica migraciones pendientes antes de importar)
   - Schedule: `0 9 1 * *` (mensual)
   - Plan: Standard (2 GB) o superior. Mismo repositorio, build y variables de entorno que el Web Service.
   - Para la primera carga: botón **Trigger Run**. Ninguna fuente está sincronizada todavía, así que importa todas (unos 10 minutos).
4. Cuando MINSAL publique un archivo nuevo, actualizar la URL de `minsal-establecimientos` (`PATCH sources/{id}/` o admin de Django).

Memoria medida por fuente (pico): cuadrantes ~520 MB, regiones ~470 MB, comunas ~440 MB, MINSAL ~290 MB, Bomberos y PDI ~240 MB.

**Tamaño de filas.** Ninguna geometría supera ~0,6 MB. Para cálculo se usan como máximo 25.000 vértices (generalización
de ~2 m, mayor solo en costas de fiordos) y para dibujo 4.000. En regiones y comunas se descartan islotes menores cuando
el archipiélago no cabe. Una fila de 11 MB (región de Magallanes completa) hizo que la base de producción cortara la
conexión y se reiniciara.

## Pruebas

`python manage.py test geografia` cubre: punto en polígono, límite entre cuadrantes, sin cobertura, unidad
jurisdiccional distinta de la más cercana, urgencias solo acreditadas, teléfonos no inventados, protección de
correcciones manuales, fuente caída sin pérdida de datos, shapefile, CSV y GeoJSON, permisos, validación de
parámetros, flujo completo (análisis → validación → directiva → 6 formatos de informe) y restauración de cambios.
Las pruebas usan geometrías mínimas de prueba; la verificación con datos reales se hizo con la importación local
(JR Lo Boza / Vecinal, Renca).

## Limitaciones conocidas

- Los cuadrantes provienen de la publicación 2018 (años 2001–2017). Pueden no reflejar delimitaciones vigentes.
- Las fuentes no traen teléfonos de cuadrantes ni de cuarteles policiales y de Bomberos: hay que cargarlos y verificarlos.
- No hay fuente estructurada oficial para SAMU, seguridad municipal ni mutualidades.
- Ninguna fuente publicada trae horarios de atención; MINSAL informa el tipo de urgencia, no el horario.
- El plano del PDF es esquemático (sin cartografía base). La imagen con mapa base la exportará el frontend (Leaflet).
- Overpass (OSM) responde 502 a ratos; el importador reintenta y, si falla, conserva los datos previos. Lo detectado en OSM no aparece en las fichas hasta que un administrador lo verifica.

## Mutual de Seguridad (centro más cercano que está atendiendo)

- La Mutual no publica su red en un formato legible por máquina (el sitio bloquea consultas automáticas). Los centros
  de la RM se precargan desde OpenStreetMap con la fuente `osm-mutualidad` (botón «Actualizar desde OpenStreetMap»
  en el panel «Red Mutual de Seguridad» o `POST admin/import/ {"fuente": "osm-mutualidad"}`). Si Overpass no responde
  se usa la copia `geografia/datos/mutual_osm.json` (descargada el 22-12-2026).
- Cada centro tiene `atiende_24h` o `horario_semanal` (`lun_vie`, `sab`, `dom` = domingo y festivos, `HH:MM-HH:MM`).
  Un centro sin horario no se considera abierto. Se edita en el panel «Red Mutual de Seguridad» del mapa.
- `mutual.resumen(lat, lon)` entrega la más cercana **abierta ahora** (hora de Chile; el servidor corre en UTC) y las de
  referencia para días hábiles y para noches/fines de semana/festivos. Festivos: fijos + Viernes y Sábado Santo;
  los que se trasladan cada año van en `settings.FERIADOS_EXTRA`.
- Al crear una instalación (`senales.py`) se geocodifica su dirección y se analiza en segundo plano: queda con cuadrante,
  servicios y mutual, «por validar». `perfil.mutualidad` guarda la de noches/fines de semana para el anexo.
