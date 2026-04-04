#!/bin/bash
# EventOS — Arranque rápido
echo ""
echo "╔══════════════════════════════════════════╗"
echo "║           EventOS — Arranque             ║"
echo "╚══════════════════════════════════════════╝"
echo ""

# Verificar Python3
if ! command -v python3 &> /dev/null; then
    echo "❌ Python3 no encontrado. Instálalo con: sudo apt install python3"
    exit 1
fi

# Verificar Flask
if ! python3 -c "import flask" 2>/dev/null; then
    echo "📦 Instalando Flask y dependencias..."
    pip3 install flask pyjwt cryptography pillow
fi

# Arrancar
cd "$(dirname "$0")/backend_py"
echo "🚀 Iniciando servidor en http://localhost:4000"
echo "   Demo: admin@demo.com / demo1234"
echo ""
python3 server.py
