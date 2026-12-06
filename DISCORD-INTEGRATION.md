# Integración de Discord · primera entrega

## Qué incluye este cambio

`discord_text.py` es un adaptador privado para el token de un bot oficial. Lee una ventana
de hasta 20 mensajes y envía el texto exacto que le entrega el núcleo, en listas separadas
de canales autorizados. No expone un puerto ni ejecuta comandos de moderación. No sigue
redirecciones, no descarga adjuntos, no activa menciones y no reintenta escrituras inciertas.
El nonce reduce duplicados durante la ventana de deduplicación de Discord; no sustituye
el registro duradero de confirmaciones de Mamás.

Es código candidato, no está conectado al `main.py` histórico ni al núcleo de Mamás. El bot
histórico permanece intacto. Los resultados leídos son datos no confiables, no instrucciones.

## Frontera propuesta para Mamás

| Capacidad | Efecto | Condición de ejecución |
| --- | --- | --- |
| Leer historial reciente | `read` | Canal autorizado; extracción aislada antes del orquestador. |
| Enviar texto | `send` | Confirmación de un solo uso emitida por el núcleo, con destinatario y texto exactos. |
| Decir una frase por voz | Por aprobar | Canal de prueba permitido; frase exacta confirmada, duración máxima y desconexión garantizada. |
| Recibir respuesta por voz | Por aprobar | Participantes informados y de acuerdo, señal de escucha, parada inmediata y sin grabación por defecto. |

El adaptador no genera, valida ni simula una aprobación humana. No debe importarse desde
una herramienta de `tools/`; el conector del núcleo lo invocaría después de verificar la
aprobación. El token del bot debe residir únicamente en configuración protegida y nunca
pasarse al modelo, a una herramienta no confiable ni a una URL. No usar tokens personales.

## Verificación local

Con Python 3.11+ y `httpx` instalado, desde la raíz:

```bash
python -m unittest -v test_discord_text
```

Las pruebas usan HTTP simulado: no se conectan a Discord ni necesitan credenciales.

## Siguiente hito

1. Aprobar el conector autenticado y exponer solo las dos acciones de texto a través del SDK;
   comprobar la confirmación exacta y la extracción aislada en el núcleo de Mamás.
2. Validar en un servidor de pruebas: canal fuera de lista, permisos de texto, confirmación
   de un solo uso, menciones, límites de frecuencia y respuesta incierta. Nunca dar al bot
   permisos de administrador para evitar resolver permisos por canal.
3. Después, probar voz de salida con un cliente mantenido que soporte DAVE en ARM64. Pasar
   una frase aprobada por el presupuesto de audio de Mamás y desconectar al completar,
   cancelar o superar el límite. Validar idas y vueltas aparte; no activar escucha continua.
4. Antes de producir un despliegue, revisar los SQLite ya rastreados en el repo público sin
   copiar ni difundir su contenido. Quitar un archivo de la rama nueva no lo borra del historial.

Referencias: [bots oficiales](https://support.discord.com/hc/es/articles/115002192352-Cuentas-de-usuario-automatizadas-Self-Bots),
[mensajes](https://docs.discord.com/developers/resources/message) y
[conexión de voz](https://docs.discord.com/developers/topics/voice-connections).
