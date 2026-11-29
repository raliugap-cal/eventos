# Arquitectura de EventOS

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
     login (SDK) ┌─────────────────────────┐
  ┌─────────────►│ Firebase Authentication │  contraseñas, bloqueo por intentos,
  │              └────────────┬────────────┘  recuperación de contraseña
  │                ID token   │ verificación de firma
  │                           ▼
  │             ┌──────────────────────────────┐
  │             │ Cloud Run: eventos-api       │  Flask + gunicorn
  │             │ cuenta de servicio dedicada  │  escala 0..N instancias
  │             └───────┬───────────────┬──────┘
  │                     │               │
  │        ┌────────────▼───┐   ┌───────▼────────────┐   ┌────────────────┐
  │        │ Cloud Firestore│   │ Cloud Storage      │   │ Secret Manager │
  │        │ (datos)        │   │ (fotos, privado)   │   │ (SIGNING_SECRET)│
  │        └────────────────┘   └────────────────────┘   └────────────────┘
  └── navegador (app.html)
```

**Por qué así:**

- **Mismo origen** (Hosting reescribe `/api/**` a Cloud Run): el frontend sigue llamando a
  `/api/...` sin CORS ni cambios de código, y Hosting cachea en su CDN lo que marcamos público.
- **Cloud Run** en vez de Cloud Functions: el backend ya era una app Flask completa; un
  contenedor la corre tal cual, sin reescribir en funciones sueltas, y escala a cero.
- **Firestore sólo accesible desde la API.** Las reglas niegan todo a clientes. Toda la
  autorización (tenant, roles) vive en un solo lugar: el backend.
- **Cuenta de servicio dedicada** con `datastore.user`, `firebaseauth.admin`,
  `storage.objectAdmin` sólo sobre el bucket y lectura de un secreto. No se usa la cuenta por
  defecto (rol Editor).

## 1.1 Autenticación y autorización

- **Firebase Authentication** guarda las credenciales. El backend nunca ve ni almacena
  contraseñas. Firebase aporta bloqueo por intentos fallidos y correo de recuperación.
- El navegador manda el **ID token** (vida de 1 h, renovado por el SDK). La API verifica su
  firma con las llaves públicas de Google (`firebase-admin`).
- **Tenant y rol** viven en `users/{uid}` de Firestore, no en el token. Se consultan en cada
  request (caché de 30 s por instancia). Así un cambio de rol o una desactivación se aplican en
  ≤ 30 s sin esperar a que expire el token.
- **Desactivar** a un usuario: perfil `is_active=0`, cuenta deshabilitada en Firebase Auth,
  refresh tokens revocados y `tokens_valid_after`, para que un token viejo no reviva si se
  reactiva la cuenta. Siempre debe quedar un admin activo.
- Alta de organización y de miembros del equipo: la API crea la cuenta con el Admin SDK. Si
  falla la escritura del perfil, la cuenta se borra para no dejar cuentas huérfanas.

## 2. Modelo de datos (Firestore)

```
tenants/{tenantId}
users/{uid}                       perfil: tenant_id, email, name, role, is_active (uid = Firebase Auth)
rate_limits/{hash}                contadores del límite de tasa (TTL automático)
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

## 5. Seguridad: problemas del código anterior corregidos

| # | Problema anterior | Riesgo | Corrección |
|---|---|---|---|
| 1 | Secreto de sesión con valor por defecto en el código | Cualquiera podía falsificar sesiones de cualquier organización | Sesiones de Firebase Auth (tokens firmados por Google) |
| 2 | Seed `admin@demo.com/demo1234` en cada arranque, también en producción | Cuenta admin con contraseña pública | Seed sólo en desarrollo |
| 3 | Check-in manual, listado de check-ins y alergias sin verificar tenant | Una organización podía leer/modificar datos de otra | `tenant_event()` en todas las rutas |
| 4 | Cualquier usuario podía crear usuarios con rol `admin` | Escalamiento de privilegios | Sólo `admin`; roles validados |
| 5 | Nombres de invitados insertados con `innerHTML` sin escapar | XSS almacenado desde el registro público ⇒ robo de la sesión del organizador | Escape de HTML en el frontend (`esc`, `jsArg` para argumentos en `onclick`) + saneamiento en el backend. Probado en navegador con nombres maliciosos |
| 6 | Errores 500 devolvían la traza | Filtración de detalles internos | Respuesta genérica; traza sólo en Cloud Logging |
| 7 | `/api/health` exponía rutas del servidor | Reconocimiento | Eliminado |
| 8 | Endpoints públicos devolvían todas las columnas del evento | Filtración de `tenant_id`, `created_by`, settings | Lista blanca de campos |
| 9 | `embed_url` de streaming sin validar | `javascript:` en iframe | Sólo `http(s)` |
| 10 | Mismo email en dos organizaciones ⇒ login ambiguo | Acceso a la cuenta equivocada | Email único (Firebase Auth) |
| 11 | Sin límite de intentos de login ni de registros | Fuerza bruta, spam de registros | Bloqueo de Firebase Auth + límite de tasa por IP en registro público (30/10 min) y alta de organizaciones (10/h) |
| 12 | Usuario desactivado conservaba acceso hasta que expirara el token (8 h) | Ex-empleados con acceso | Corte en ≤ 30 s y revocación de tokens |
| 13 | Credenciales demo precargadas en el formulario de login | Credencial pública visible | Eliminadas |
| 14 | Export CSV con datos de invitados tal cual | Inyección de fórmulas al abrir en Excel (`=HYPERLINK(...)`) | Prefijo `'` en celdas que empiezan con `= + - @` |

## 6. Errores funcionales del código anterior corregidos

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
- Montos con `float` (0.1 + 0.2 ≠ 0.3); ahora centavos enteros con `Decimal`.
- La búsqueda de invitados no encontraba apellidos con apóstrofe ("D'Angelo" buscando "angelo").

## 7. Costos (estimación, a validar con el uso real)

Con tráfico bajo/medio buena parte cae en las capas gratuitas: Cloud Run (2 M requests/mes),
Firestore (50 k lecturas y 20 k escrituras por día) y Hosting. Costos que crecen con el uso:

- **Lecturas Firestore**: el listado de invitados lee la lista del evento; los conteos usan
  agregaciones (1 lectura por cada 1 000 entradas). La landing y páginas públicas se cachean en la CDN.
- **`min-instances=1`** el día del evento: evita arranques en frío de ~2-4 s en el check-in a
  cambio de un costo pequeño mientras esté activo. Volver a 0 al terminar.
- **Storage**: ~0.5 MB por foto procesada.

## 8. Límite de tasa: decisión consciente

El contador vive en Firestore (las instancias de Cloud Run no comparten memoria). La IP se toma
del primer valor de `X-Forwarded-For`. Ese valor es falsificable, así que un atacante decidido
puede evadir el límite. Se eligió así porque la alternativa (tomar una IP de proxy) arriesga
agrupar a todos los invitados en una sola IP y **bloquear registros legítimos el día del
evento**. Si se necesita protección fuerte contra bots: Cloud Armor (requiere balanceador, con
costo mensual) o Firebase App Check con reCAPTCHA.

## 9. Pendientes recomendados

1. **App Check / Cloud Armor** si aparece abuso automatizado en el registro público.
2. **Plantillas de correo** de Firebase Auth en español (consola → Authentication → Plantillas).
3. **Dominio propio** en Firebase Hosting; actualizar `APP_URL` (va dentro de los QR) antes de
   enviar invitaciones.
4. **Alertas** en Cloud Monitoring: errores 5xx y latencia de `/api/checkin/scan`.
