# claud-gif

Versión orientada a **GitHub Codespaces** y ejecución remota segura del bot de stickers de WhatsApp (`#m-ga`, `#s`, `#s+a`, `#tomp4`, `#toimg`, `#s-name`, `#recortar` y comandos de dueño), con **panel web local** para vincular la cuenta mediante **código QR** o **código de vinculación por número de teléfono**, además de modo consola (`--headless`).

## Ejecución 100% local con HTTPS (recomendado)

1. Instala las dependencias:
   ```bash
   pip install -r requirements.txt
   ```
2. Inicia el servidor web local sobre HTTPS (`https://127.0.0.1:8443/`):
   ```bash
   python main.py
   ```
   (O con `--demo` para probar sin WhatsApp real.)
3. **Certificado local**: al arrancar por primera vez, se genera automáticamente un certificado autofirmado para `localhost` / `127.0.0.1` en la carpeta local `certs/` (ignorada por Git). Acepta el aviso del navegador la primera vez.
4. **Contraseña maestra local**: no necesitas variables de entorno. En el primer acceso, el panel te pedirá crear una contraseña maestra; solo se guarda su hash PBKDF2-HMAC-SHA256 + sal aleatoria en `auth.json` (ignorado por Git) y la sesión usa cookie `HttpOnly; Secure; SameSite=Strict`.
5. **Control por pestaña activa**: mientras la pestaña esté visible (`document.visibilityState === "visible"`), envía un *heartbeat* cada 2 s. Si cambias de pestaña, minimizas o cierras la ventana (tras ~6 s sin heartbeat), el bot pausa automáticamente la escucha/procesamiento y lo reanuda al volver.

## Abrir y ejecutar en GitHub Codespaces

1. Sube o abre la carpeta `claud-gif` en un repositorio de GitHub y crea un Codespace (**Code → Codespaces → Create codespace**).
2. El archivo [.devcontainer/devcontainer.json](.devcontainer/devcontainer.json) ejecuta automáticamente [.devcontainer/setup.sh](.devcontainer/setup.sh), que instala `ffmpeg`/`ffprobe` y las dependencias de Python ([requirements.txt](requirements.txt)).
3. Inicia el panel web (puerto `8080` reenviado de forma **privada**):
   ```bash
   python main.py
   ```
   O en modo demostración sin WhatsApp real:
   ```bash
   python main.py --demo
   ```
4. En la consola aparecerá el **token de acceso** y la URL con `?token=...`. Abre el puerto reenviado `8080` en Codespaces e ingresa el token (se guarda en una cookie `HttpOnly`).

## Cómo vincular WhatsApp en la interfaz web

1. **Con código QR**: deja seleccionado **Código QR** y pulsa **Iniciar**. Escanea el QR en tu teléfono (*WhatsApp → Dispositivos vinculados*).
2. **Con código de vinculación**: selecciona **Código por número**, escribe tu número con código de país sin `+` ni espacios (ej. `50212345678`) y pulsa **Iniciar**. Aparecerá el código de 8 caracteres para ingresarlo en *WhatsApp → Dispositivos vinculados → Vincular con número*.

## Modo consola (`--headless`)

- Con QR en terminal:
  ```bash
  python main.py --headless
  ```
- Con código de vinculación:
  ```bash
  python main.py --headless --pairing-number 50212345678
  ```
- Detén limpiamente con `Ctrl+C`.

## Despliegue en Vercel (arquitectura híbrida y limitaciones reales)

Vercel ejecuta funciones **serverless** (efímeras y sin estado), por lo que conviene tener claras sus capacidades y límites:

- **Qué funciona nativamente en Vercel**:
  - El panel web seguro ([api/index.py](api/index.py) + [vercel.json](vercel.json)), autenticación obligatoria mediante `CLAUD_GIF_TOKEN` (cookie `HttpOnly; SameSite=Lax; Secure`), protección contra *path traversal*, vista de QR/código por número y **polling** automático (sin depender de SSE largos).
  - Modo **Demo** (`FakeBackend`) si no se configura un worker externo, o modo **Proxy** hacia un worker persistente.
- **Limitaciones reales de Vercel**:
  - **Sin conexiones WebSocket persistentes**: `neonize` (WhatsApp) necesita un proceso vivo de larga duración; las funciones serverless se detienen tras responder.
  - **Sin disco persistente**: solo `/tmp` es escribible y se borra en cada arranque en frío (no conserva `whatsapp.db` ni `output/`).
  - **Límite de tamaño (250 MB) y sin FFmpeg**: `ffmpeg`/`ffprobe` y `neonize` no caben cómodamente en una función serverless. Para desplegar solo el panel/proxy en Vercel, usa [requirements-vercel.txt](requirements-vercel.txt) como `requirements.txt`.
- **Arquitectura recomendada**:
  - **Vercel**: aloja el panel web autenticado.
  - **Worker persistente** (Codespaces, VPS, Railway o Fly.io ejecutando `python main.py` con `ffmpeg` y `neonize`): mantiene la sesión de WhatsApp y procesa `#m-ga`, `#s+a`, `#tomp4`, `#s-name`.
  - Variables de entorno en Vercel:
    - `CLAUD_GIF_TOKEN` (**obligatoria**): token secreto para acceder al panel. Si falta, la función responde `503` por seguridad.
    - `CLAUD_GIF_WORKER_URL` (opcional): URL del worker externo; si se omite, Vercel arranca en modo demo.
    - `CLAUD_GIF_WORKER_TOKEN` (opcional): token de acceso del worker externo.

## Seguridad y precauciones

- **Token de acceso obligatorio**: el panel web escucha en `127.0.0.1:8080` y exige token (`CLAUD_GIF_TOKEN` o uno aleatorio por sesión). No hagas público el puerto `8080` en Codespaces.
- **Sin secretos en el repositorio**: `.gitignore` excluye `session/`, `whatsapp.db*`, `temp/`, `logs/`, `output/`, `settings.json` y `.env`.
- **Limpieza al desvincular**: el botón **Cerrar sesión** desvincula el dispositivo y elimina la base de sesión (`whatsapp.db*`) y los archivos temporales.
- **Riesgo de cuenta WhatsApp**: WhatsApp no permite oficialmente bots en cuentas normales. Usa preferiblemente un número secundario y mantén `#publico off` (por defecto solo responde a tu cuenta vinculada y dueños configurados).
