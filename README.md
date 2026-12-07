# PetHub

Repositorio organizado en módulos para facilitar su mantenimiento.

## Estructura

```text
PetHub/
├── frontend/
│   ├── templates/
│   └── static/
├── backend/
│   ├── app.py
│   ├── requirements.txt
│   └── data/
│       └── uploads/
├── database/
│   └── pethub.db (local; excluida de Git)
├── docs/
│   └── ESTRUCTURA.md
├── abrir.bat
├── README.md
└── .gitignore
```

## Ejecutar en Windows

1. Instala Python 3.
2. Haz doble clic en `abrir.bat`.
3. Abre http://127.0.0.1:8000.

## Publicar en GitHub

Descomprime este ZIP y sube el contenido de la carpeta `PetHub` al repositorio.
No publiques bases de datos con datos reales, fotografías privadas, credenciales ni archivos `.env`.

## Tecnología

El servidor está hecho con Python y Flask. No se incluye `package.json` porque el proyecto no usa Node.js/npm actualmente.
