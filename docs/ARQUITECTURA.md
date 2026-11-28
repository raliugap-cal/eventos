# Arquitectura de EventOS v2

## 1. Vista general

```
                 Navegador (organizador / invitado)
                               │ HTTPS (un solo dominio)
                               ▼
                ┌──────────────────────────────┐
                │      Firebase Hosting (CDN)  │  HTML/JS/CSS estáticos
                │  /api/** ──rewrite──┐        │  + caché de miniaturas y
                └─────────────────────┼────────┘    endpoints públicos
                                      ▼
                ┌──────────────────────────────┐
                │ Cloud Run: eventos-api       │  Flask + gunicorn
                │ cuenta de servicio dedicada  │  escala 0..N instancias
                └───────┬───────────────┬──────┘
                        │               │
           ┌────────────▼───┐   ┌───────▼────────────┐   ┌────────────────┐
           │ Cloud Firestore│   │ Cloud Storage      │   │ Secret Manager │
           │ (datos)        │   │ (fotos, privado)   │   │ (JWT_SECRET)   │
           └────────────────┘   └────────────────────┘   └────────────────┘
```

**Por qué así:**

- **Mismo origen** (Hosting reescribe `/api/**` a Cloud Run): el frontend sigue llamando a
  `/api/...` sin CORS ni cambios de código, y Hosting cachea en su CDN lo que marcamos público.
- **Cloud Run** en vez de Cloud Functions: el backend ya era una app Flask completa; un
  contenedor la corre tal cual, sin reescribir en funciones sueltas, y escala a cero.
- **Firestore sólo accesible desde la API.** Las reglas niegan todo a clientes. Toda la
  autorización (tenant, roles) vive en un solo lugar: el backend.
- **Cuenta de servicio dedicada** con `datastore.user` + `storage.objectAdmin` sólo sobre el
  bucket + lectura de un secreto. No se usa la cuenta por defecto (rol Editor).

## 2. Modelo de datos (Firestore)

```
tenants/{tenantId}
users/{userId}                    tenant_id, email, password_hash, role, is_active
user_emails/{email}               índice de unicidad global de email (create() atómico)
vendors/{vendorId}                tenant_id, ...
qr_tokens/{token}                 guest_id, event_id, tenant_id, is_used → búsqueda O(1) al escanear
events/{eventId}                  tenant_id, status, deleted_at, show_on_landing, ...
  guests/{guestId}                allergies[] embebidas, qr_token, checked_in, seat, search_keywords[]
  checkins/{guestId}              id = guestId ⇒ un check-in por invitado, garantizado
  seats/{n}                       asientos 1..capacidad del registro público
  public_emails/{email}           lock de email del registro público
  zones/{zoneId}
  raffles/{raffleId}              winners[] embebidos (registro histórico inmutable)
    slots/{posición}              nunca más de max_winners
    guest_wins/{guestId}          nadie gana dos veces la misma rifa
  raffle_winners/{guestId}        exclusión de ganadores previos del evento
  schedule/{itemId}
  vendors/{eventVendorId}         budget{} embebido
  budget_categories/{id}
  expenses/{id}
  photos/{photoId}                metadatos; binarios en Storage
  import_batches/{id}
  config/streaming | config/gallery | config/budget
```

Criterios:

- **Subcolecciones por evento**: todo lo de un evento se lee con rutas cortas, sin `JOIN`.
- **Embebido cuando es pequeño y se lee junto** (alergias, ganadores, presupuesto del proveedor).
- **Desnormalización mínima y explícita**: `checked_in` en el invitado (para filtrar/contar),
  nombre del ganador en la rifa (historial que no debe cambiar si se edita al invitado).
- **Sin imágenes en Firestore** (límite 1 MiB por documento y se cobra la lectura completa).
  Los QR se generan al vuelo desde el token; las fotos viven en Storage.
- **Índices**: `firestore.indexes.json` declara los compuestos necesarios y **excluye del
  índice** campos grandes que nunca se consultan (alergias, ganadores, metadata), lo que ahorra
  costo de escritura y evita el límite de entradas de índice por documento.

## 3. Concurrencia: decisiones probadas con el emulador

Las tres operaciones críticas del día del evento se diseñaron **sin transacciones de
lectura-escritura**, usando `create()` (falla si el documento ya existe) dentro de un batch
atómico. Motivo: en las pruebas, la versión con transacciones bajo carga simultánea
provocaba bloqueos de ~20 s y rechazos masivos.

| Operación | Garantía | Mecanismo | Prueba |
|---|---|---|---|
| Check-in | Un invitado entra una sola vez | `create(checkins/{guestId})` | 8 escaneos simultáneos ⇒ 1 entra, 7 "ya usado" |
| Registro público | Nunca se excede la capacidad | `create(seats/{n})`, n ≤ capacidad − invitados sin asiento | 12 simultáneos con cupo 3 ⇒ exactamente 3, ~0.1 s |
| Registro público | Email único | `create(public_emails/{email})` | 6 simultáneos mismo email ⇒ 1 |
| Rifa | ≤ max_winners, sin ganador repetido | `create(slots/{pos})` + `create(guest_wins/{gid})` | 6 sorteos simultáneos ⇒ exactamente max_winners |

## 4. Fotos

1. Upload multipart a la API (lotes ≤ 24 MB; Cloud Run admite 32 MiB por request).
2. Pillow corrige orientación EXIF, **elimina metadatos (GPS)**, redimensiona a 1600 px
   y genera miniatura de 400 px. Protegido contra *decompression bombs*.
3. Se guardan en `gs://<proyecto>-eventos-media/tenants/{t}/events/{e}/photos/{p}/`.
4. Entrega:
   - Miniaturas: `/api/media/.../thumb`, `Cache-Control: public` ⇒ la CDN de Hosting las sirve
     sin tocar Cloud Run ni Storage en vistas repetidas. El id UUID4 actúa como capacidad.
   - Imagen completa: URL firmada (HMAC + expiración 15 min), mismo origen, así `<a download>`
     sigue funcionando en el frontend.

## 5. Seguridad: problemas de la v1 corregidos

| # | Problema en v1 | Riesgo | Corrección |
|---|---|---|---|
| 1 | `JWT_SECRET` con valor por defecto en el código | Cualquiera podía falsificar sesiones de cualquier organización | Obligatorio (≥32) en producción, vía Secret Manager |
| 2 | Seed `admin@demo.com/demo1234` en cada arranque, también en producción | Cuenta admin con contraseña pública | Seed sólo en desarrollo |
| 3 | Check-in manual, listado de check-ins y alergias sin verificar tenant | Una organización podía leer/modificar datos de otra | `tenant_event()` en todas las rutas |
| 4 | Cualquier usuario podía crear usuarios con rol `admin` | Escalamiento de privilegios | Sólo `admin`; roles validados |
| 5 | Nombres de invitados insertados con `innerHTML` sin escapar | XSS almacenado desde el registro público ⇒ robo del token del organizador | Saneamiento de `<` `>` en toda entrada (defensa en profundidad) |
| 6 | Errores 500 devolvían la traza | Filtración de detalles internos | Respuesta genérica; traza sólo en Cloud Logging |
| 7 | `/api/health` exponía rutas del servidor | Reconocimiento | Eliminado |
| 8 | Endpoints públicos devolvían todas las columnas del evento | Filtración de `tenant_id`, `created_by`, settings | Lista blanca de campos |
| 9 | `embed_url` de streaming sin validar | `javascript:` en iframe | Sólo `http(s)` |
| 10 | Mismo email en dos organizaciones ⇒ login ambiguo | Acceso a la cuenta equivocada | Email único global atómico |

## 6. Errores funcionales de la v1 corregidos

- **Los QR no eran QR**: se dibujaba un patrón pseudoaleatorio que ningún lector podía
  decodificar. Ahora son QR estándar (`segno`).
- El escáner sólo aceptaba el token; un lector físico "teclea" la URL completa del QR ⇒ fallaba.
  Ahora acepta ambos.
- Carreras en check-in, capacidad y rifas (ver §3).
- Borrar un invitado con check-in fallaba (llave foránea) ⇒ error 500.
- Borrar una categoría con gastos fallaba (llave foránea).
- "Gastado por proveedor" siempre daba 0 (sumaba por un campo que el frontend no envía).
- `PUT` de gasto reseteaba el estado a `pending`; `PUT` de foto reseteaba el orden; `PUT` de
  zona/agenda ponía `NULL` en campos omitidos. Ahora las actualizaciones son parciales.
- Horas guardadas en UTC sin zona ⇒ el navegador las mostraba desfasadas. Ahora ISO-8601 con `Z`.
- Parámetros `limit`/`offset` no numéricos ⇒ error 500.
- Fotos con orientación EXIF salían giradas; conservaban la ubicación GPS del teléfono.

## 7. Costos (estimación, a validar con el uso real)

Con tráfico bajo/medio buena parte cae en las capas gratuitas: Cloud Run (2 M requests/mes),
Firestore (50 k lecturas y 20 k escrituras por día) y Hosting. Costos que crecen con el uso:

- **Lecturas Firestore**: el listado de invitados lee la lista del evento; los conteos usan
  agregaciones (1 lectura por cada 1 000 entradas). La landing y páginas públicas se cachean en la CDN.
- **`min-instances=1`** el día del evento: evita arranques en frío de ~2-4 s en el check-in a
  cambio de un costo pequeño mientras esté activo. Volver a 0 al terminar.
- **Storage**: ~0.5 MB por foto procesada.

## 8. Pendientes recomendados (siguiente fase)

1. **Firebase Authentication / Identity Platform** en lugar del JWT propio: MFA, recuperación de
   contraseña, bloqueo por intentos y revocación de sesiones. Requiere cambiar el login del frontend.
2. **Escapar HTML en el frontend** (`app.html` usa `innerHTML` con datos): el saneamiento del
   backend mitiga, pero la corrección de raíz está en el cliente.
3. **Rate limiting** en login y registro público (Cloud Armor o App Check).
4. Montos en **centavos enteros** si el módulo de presupuesto se usará para contabilidad.
5. Revocar sesiones al desactivar un usuario (hoy el JWT vive hasta 8 h).
