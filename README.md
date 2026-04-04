# EventOS — Plataforma de Gestión de Eventos Sociales

## Stack
- **Backend**: Python 3 + Flask + SQLite (zero config, DB se crea automáticamente)
- **Frontend**: SPA HTML/CSS/JS — sin frameworks, cero dependencias en cliente
- **Auth**: JWT (PyJWT) + PBKDF2-SHA256
- **QR**: PIL/Pillow (generación de imágenes)

---

## Requisitos

| Software | Versión mínima |
|----------|---------------|
| Python   | 3.8+          |
| pip      | cualquiera    |

**Dependencias Python** (se instalan con un comando):
```
flask  pyjwt  cryptography  pillow
```

---

## Arranque en 2 pasos

```bash
# 1. Instalar dependencias (solo la primera vez)
pip3 install flask pyjwt cryptography pillow

# 2. Arrancar
cd backend_py
python3 server.py
```

O usa el script de arranque:
```bash
bash start.sh
```

Luego abre: **http://localhost:4000**

---

## Credenciales demo
| Campo    | Valor           |
|----------|-----------------|
| Email    | admin@demo.com  |
| Password | demo1234        |

---

## Páginas del sistema

### Panel de administración (requiere login)
| URL        | Descripción                                  |
|------------|----------------------------------------------|
| `/app.html` | Login → dashboard → gestión completa        |

### Páginas públicas (para invitados, sin login)
| URL                                     | Descripción                           |
|-----------------------------------------|---------------------------------------|
| `/registro.html?e=EVENT_ID`             | Registro del invitado + genera QR     |
| `/acceso.html?t=QR_TOKEN`               | Ver QR personal + estado check-in     |

---

## Flujo completo

```
ORGANIZADOR                         INVITADO
     │                                  │
     ▼                                  │
Login en /app.html                      │
     │                                  │
Crear evento → Publicar                 │
     │                  ──────────►  /registro.html?e=ID
     │                               Completa nombre, alergias, RSVP
     │                                  │
     │                               Recibe QR único
     │                               /acceso.html?t=TOKEN
     │
     ▼
Día del evento — Check-in:
  Abrir /app.html → Check-in Scanner
  Escanear QR del invitado → ✅ < 200ms
     │
     ▼
Dashboard en tiempo real:
  Stats de asistencia, zonas, check-ins
     │
     ▼
Rifa en vivo:
  Crear rifa → Configurar reglas → ¡Sortear!
  Ganador aparece en pantalla
```

---

## API REST — Referencia rápida

### Auth
```
POST  /api/auth/login          → {token, user}
POST  /api/auth/register       → {token, user}
GET   /api/auth/me             → {user}
POST  /api/auth/users          → Crear usuario del equipo
GET   /api/auth/users          → Listar equipo
```

### Eventos
```
GET    /api/events             → Listar todos
POST   /api/events             → Crear
GET    /api/events/:id         → Detalle
PUT    /api/events/:id         → Actualizar
PATCH  /api/events/:id/status  → Cambiar estado
DELETE /api/events/:id         → Eliminar
GET    /api/events/:id/stats   → Stats en tiempo real
```

### Invitados
```
GET    /api/events/:id/guests              → Listar (filtros: zone, type, rsvp, search)
POST   /api/events/:id/guests              → Crear invitado
POST   /api/events/:id/guests/import       → Importar CSV masivo
GET    /api/events/:id/guests/:gid         → Detalle + QR + alergias
PUT    /api/events/:id/guests/:gid         → Actualizar
DELETE /api/events/:id/guests/:gid         → Eliminar
GET    /api/events/:id/guests/:gid/qr      → Obtener QR
POST   /api/events/:id/guests/:gid/qr/regenerate  → Nuevo QR
POST   /api/events/:id/guests/:gid/allergies       → Agregar alergia
```

### Check-in
```
POST  /api/checkin/scan              → Validar QR y registrar entrada
POST  /api/checkin/manual            → Check-in manual por ID
GET   /api/checkin/validate/:token   → Estado QR (público, sin auth)
GET   /api/checkin/qr-image/:token   → Imagen QR (público)
GET   /api/checkin/event/:id         → Listado de check-ins
```

### Rifas
```
GET   /api/events/:id/raffles              → Listar con ganadores
POST  /api/events/:id/raffles              → Crear con reglas
GET   /api/events/:id/raffles/:rid/eligible → Pool de elegibles
POST  /api/events/:id/raffles/:rid/draw    → ¡Ejecutar sorteo!
```

### Zonas, Agenda, Proveedores, Streaming
```
GET/POST/PUT/DELETE  /api/events/:id/zones
GET/POST/PUT/DELETE  /api/events/:id/schedule
GET/PUT              /api/events/:id/streaming
GET/POST/PUT/DELETE  /api/vendors
POST/GET             /api/vendors/events/:id/vendors
```

### Públicos (sin auth)
```
GET   /api/events/public/:id              → Info del evento
POST  /api/events/public/:id/register     → Registro del invitado
GET   /api/events/public/:id/guests/:gid/qr → QR del invitado
```

---

## Estructura del proyecto

```
eventos/
├── start.sh                    ← Arranque rápido
├── README.md
├── backend_py/
│   ├── server.py               ← Backend completo (Flask, ~600 líneas)
│   └── data/
│       └── eventos.db          ← SQLite, auto-creado al arrancar
└── frontend/
    └── public/
        ├── app.html            ← SPA admin (login, dashboard, todas las páginas)
        ├── registro.html       ← Registro público de invitado
        ├── acceso.html         ← QR personal del invitado
        └── index.html          ← Redirect a app.html
```

---

## Módulos implementados

| Módulo          | Estado | Descripción                                         |
|-----------------|--------|-----------------------------------------------------|
| Auth            | ✅      | Login, registro de org, JWT, equipo                 |
| Eventos         | ✅      | CRUD completo, estados, stats en tiempo real        |
| Invitados       | ✅      | CRUD, importación CSV, zonas, alergias              |
| QR              | ✅      | Generación, regeneración, validación anti-dup       |
| Check-in        | ✅      | Scanner QR, manual, offline sync, duplicate guard   |
| Rifas           | ✅      | Motor criptográfico, reglas, múltiples premios       |
| Zonas           | ✅      | Gestión de áreas, capacidades, mapa de colores      |
| Alergias        | ✅      | 12 tipos de alérgenos, severidad, notas             |
| Agenda          | ✅      | Timeline del evento, tipos de acto                  |
| Proveedores     | ✅      | Gestión, acceso por evento, código de acceso        |
| Streaming       | ✅      | YouTube/Vimeo/Custom, control de visibilidad        |
| Registro público| ✅      | Auto-registro de invitado sin cuenta                |
| Importación CSV | ✅      | Masiva con deduplicación y reporte de errores       |
| Dashboard       | ✅      | Stats, zonas, check-ins recientes, alergias         |

---

## Variables de entorno

```bash
PORT=4000                    # Puerto del servidor
JWT_SECRET=cambia_esto       # Clave JWT (¡cambiar en producción!)
APP_URL=http://localhost:4000 # URL base para QR codes
```
