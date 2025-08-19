"""
Author: Devin Fitch
Date: August 19, 2025
Description: Fully automated Twilio <Stream> + OpenAI Realtime telemarketing AI.
             Prints Twilio-ready URLs and TwiML automatically.
"""

import os, asyncio, json, base64, audioop, traceback, aiohttp
from quart import Quart, Response, websocket, request
from typing import Optional
import logging

# Setup logging
logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

# ─────────────────────────────────────────────────────────────
# Environment
# ─────────────────────────────────────────────────────────────
OPENAI_API_KEY = os.getenv("OPENAI_API_KEY")
PUBLIC_URL = os.getenv("PUBLIC_URL")  # ngrok detected automatically

if not OPENAI_API_KEY:
    raise RuntimeError("Missing OPENAI_API_KEY environment variable")
if not PUBLIC_URL:
    raise RuntimeError("Missing PUBLIC_URL environment variable")

# Validate API key format
if not OPENAI_API_KEY.startswith('sk-') or len(OPENAI_API_KEY) < 20:
    raise RuntimeError("Invalid OPENAI_API_KEY format. Should start with 'sk-' and be at least 20 characters long.")

logger.info(f"Using OpenAI API key: {OPENAI_API_KEY[:7]}...{OPENAI_API_KEY[-4:]}")

# Ensure PUBLIC_URL doesn't have protocol
if PUBLIC_URL.startswith('http://') or PUBLIC_URL.startswith('https://'):
    PUBLIC_URL = PUBLIC_URL.split('://', 1)[1]

VOICE_URL = f"https://{PUBLIC_URL}/voice"
WEBHOOK_URL = f"https://{PUBLIC_URL}/webhook"
WSS_URL = f"wss://{PUBLIC_URL}/stream"

# TwiML for Twilio
TWIML = f'<?xml version="1.0" encoding="UTF-8"?><Response><Connect><Stream url="{WSS_URL}"/></Connect></Response>'

# Print Twilio URLs
print("\n================ Twilio Setup Info ================\n")
print(f"Voice URL (set in Twilio Webhook POST): {VOICE_URL}")
print(f"Webhook URL (DTMF keypresses): {WEBHOOK_URL}")
print(f"WSS WebSocket URL (for <Stream>): {WSS_URL}")
print("\nTwilio-ready <Stream> TwiML:\n")
print(TWIML)
print("\n===================================================\n")

# ─────────────────────────────────────────────────────────────
# Audio constants & helpers
# ─────────────────────────────────────────────────────────────
TWILIO_RATE = 8000
OPENAI_RATE = 24000  # Updated to match OpenAI Realtime API requirements
SAMPLE_WIDTH = 2
CHANNELS = 1
TWILIO_FRAME_SAMPLES = 160
TWILIO_FRAME_BYTES = TWILIO_FRAME_SAMPLES

def mulaw8k_to_pcm16_24k(mulaw_bytes: bytes) -> bytes:
    """Convert Twilio's μ-law 8kHz to PCM16 24kHz for OpenAI"""
    if not mulaw_bytes:
        return b""
    try:
        # Convert μ-law to PCM16 at 8kHz
        pcm16_8k = audioop.ulaw2lin(mulaw_bytes, 2)
        # Resample from 8kHz to 24kHz
        pcm16_24k, _ = audioop.ratecv(pcm16_8k, 2, 1, TWILIO_RATE, OPENAI_RATE, None)
        return pcm16_24k
    except Exception as e:
        logger.error(f"Audio conversion error (μ-law to PCM): {e}")
        return b""

def pcm16_24k_to_mulaw8k(pcm16_bytes: bytes) -> bytes:
    """Convert PCM16 24kHz from OpenAI to μ-law 8kHz for Twilio"""
    if not pcm16_bytes:
        return b""
    try:
        # Resample from 24kHz to 8kHz
        pcm16_8k, _ = audioop.ratecv(pcm16_bytes, 2, 1, OPENAI_RATE, TWILIO_RATE, None)
        # Convert PCM16 to μ-law
        return audioop.lin2ulaw(pcm16_8k, 2)
    except Exception as e:
        logger.error(f"Audio conversion error (PCM to μ-law): {e}")
        return b""

def chunk_mulaw_20ms(mulaw_bytes: bytes):
    """Chunk μ-law audio into 20ms frames for Twilio"""
    for i in range(0, len(mulaw_bytes), TWILIO_FRAME_BYTES):
        chunk = mulaw_bytes[i:i+TWILIO_FRAME_BYTES]
        if len(chunk) == TWILIO_FRAME_BYTES:  # Only yield complete frames
            yield chunk

# ─────────────────────────────────────────────────────────────
# OpenAI Realtime connection
# ─────────────────────────────────────────────────────────────
OPENAI_REALTIME_URL = "wss://api.openai.com/v1/realtime?model=gpt-4o-realtime-preview-2024-12-17"

async def connect_openai_realtime():
    """Establish connection to OpenAI Realtime API"""
    try:
        session = aiohttp.ClientSession()
        ws = await session.ws_connect(
            OPENAI_REALTIME_URL,
            headers={
                "Authorization": f"Bearer {OPENAI_API_KEY}",
                "OpenAI-Beta": "realtime=v1",
            },
            timeout=aiohttp.ClientTimeout(total=30),
            autoping=True,
            heartbeat=20,
        )
        
        # Configure session with proper voice and instructions
        await ws.send_json({
            "type": "session.update",
            "session": {
                "modalities": ["text", "audio"],
                "instructions": (
                    "You are a professional, warm insurance assistant making outbound calls. "
                    "Always start by introducing yourself as an AI assistant on a recorded line. "
                    "Ask permission to continue the call. Keep responses concise and natural. "
                    "If discussing insurance plans, collect zip code and age first. "
                    "Never guarantee eligibility or pricing - always include disclaimers. "
                    "If caller requests human agent, offer to transfer immediately. "
                    "Be respectful of 'no thank you' responses and offer to remove from call list."
                ),
                "voice": "fable",  # Voice options are alloy, echo, fable, onyx, nova, shimmer
                "input_audio_format": "pcm16",
                "output_audio_format": "pcm16",
                "input_audio_transcription": {
                    "model": "whisper-1"
                },
                "turn_detection": {
                    "type": "server_vad",
                    "threshold": 0.5,
                    "prefix_padding_ms": 300,
                    "silence_duration_ms": 200
                }
            }
        })
        
        logger.info("Connected to OpenAI Realtime API")
        return ws, session
    except Exception as e:
        logger.error(f"Failed to connect to OpenAI: {e}")
        raise

# ─────────────────────────────────────────────────────────────
# Twilio <Stream> handler
# ─────────────────────────────────────────────────────────────
async def handle_call(twilio_ws):
    """Handle Twilio WebSocket stream and bridge to OpenAI"""
    logger.info("Twilio connected to /stream")
    
    try:
        openai_ws, openai_session = await connect_openai_realtime()
    except Exception as e:
        logger.error(f"Failed to connect to OpenAI: {e}")
        await twilio_ws.close()
        return

    stream_sid: Optional[str] = None
    call_sid: Optional[str] = None
    input_buffer_pcm16 = bytearray()
    
    async def from_twilio_to_openai():
        """Forward audio from Twilio to OpenAI"""
        nonlocal stream_sid, call_sid, input_buffer_pcm16
        try:
            while True:
                try:
                    raw_message = await twilio_ws.receive()
                    if raw_message is None:
                        break
                    data = json.loads(raw_message)
                    event = data.get("event")
                    
                    if event == "start":
                        stream_sid = data["start"]["streamSid"]
                        call_sid = data["start"].get("callSid")
                        logger.info(f"Call started - StreamSid: {stream_sid}, CallSid: {call_sid}")
                        
                    elif event == "media":
                        if not stream_sid:
                            continue
                            
                        # Decode and convert audio
                        b64_audio = data["media"]["payload"]
                        mulaw_audio = base64.b64decode(b64_audio)
                        pcm16_24k = mulaw8k_to_pcm16_24k(mulaw_audio)
                        
                        if pcm16_24k:
                            input_buffer_pcm16.extend(pcm16_24k)
                            
                            # Send audio in larger chunks to reduce API calls
                            if len(input_buffer_pcm16) >= 4800:  # ~100ms at 24kHz
                                await openai_ws.send_json({
                                    "type": "input_audio_buffer.append",
                                    "audio": base64.b64encode(bytes(input_buffer_pcm16)).decode("utf-8")
                                })
                                input_buffer_pcm16.clear()
                                
                    elif event == "stop":
                        logger.info("Call ended by Twilio")
                        break
                        
                except json.JSONDecodeError:
                    logger.warning("Received invalid JSON from Twilio")
                except Exception as e:
                    logger.error(f"Error processing Twilio message: {e}")
                    
        except Exception as e:
            logger.error(f"Twilio->OpenAI error: {e}")
        finally:
            # Send any remaining audio
            if input_buffer_pcm16:
                try:
                    await openai_ws.send_json({
                        "type": "input_audio_buffer.append",
                        "audio": base64.b64encode(bytes(input_buffer_pcm16)).decode("utf-8")
                    })
                    input_buffer_pcm16.clear()
                except:
                    pass

    async def from_openai_to_twilio():
        """Forward audio from OpenAI to Twilio"""
        nonlocal stream_sid
        try:
            async for msg in openai_ws:
                if msg.type == aiohttp.WSMsgType.TEXT:
                    try:
                        data = json.loads(msg.data)
                        msg_type = data.get("type")
                        
                        if msg_type == "response.audio.delta":
                            if not stream_sid:
                                continue
                                
                            # Get audio delta from OpenAI
                            audio_b64 = data.get("delta", "")
                            if not audio_b64:
                                continue
                                
                            pcm16_chunk = base64.b64decode(audio_b64)
                            mulaw_audio = pcm16_24k_to_mulaw8k(pcm16_chunk)
                            
                            # Send in proper 20ms chunks
                            for frame in chunk_mulaw_20ms(mulaw_audio):
                                await twilio_ws.send(json.dumps({
                                    "event": "media",
                                    "streamSid": stream_sid,
                                    "media": {
                                        "payload": base64.b64encode(frame).decode("utf-8")
                                    }
                                }))
                                
                        elif msg_type == "error":
                            logger.error(f"OpenAI error: {data}")
                            
                        elif msg_type in ["response.done", "session.created"]:
                            logger.info(f"OpenAI event: {msg_type}")
                            
                    except json.JSONDecodeError:
                        logger.warning("Invalid JSON from OpenAI")
                    except Exception as e:
                        logger.error(f"Error processing OpenAI message: {e}")
                        
                elif msg.type == aiohttp.WSMsgType.ERROR:
                    logger.error(f"OpenAI WebSocket error: {openai_ws.exception()}")
                    break
                    
        except Exception as e:
            logger.error(f"OpenAI->Twilio error: {e}")

    # Run both directions concurrently
    tasks = [
        asyncio.create_task(from_twilio_to_openai()),
        asyncio.create_task(from_openai_to_twilio()),
    ]
    
    try:
        done, pending = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        
        # Cancel remaining tasks
        for task in pending:
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
                
    except Exception as e:
        logger.error(f"Error in call handling: {e}")
    finally:
        # Cleanup connections
        try:
            await openai_ws.close()
        except:
            pass
        try:
            await openai_session.close()
        except:
            pass
        try:
            await twilio_ws.close()
        except:
            pass

# ─────────────────────────────────────────────────────────────
# Quart routes
# ─────────────────────────────────────────────────────────────
app = Quart(__name__)

@app.route("/voice", methods=["POST"])
async def voice():
    """Handle incoming Twilio voice webhook"""
    form_data = await request.form
    from_number = form_data.get("From", "Unknown")
    to_number = form_data.get("To", "Unknown")
    call_sid = form_data.get("CallSid", "Unknown")
    
    logger.info(f"Incoming call: {from_number} -> {to_number} (CallSid: {call_sid})")
    
    return Response(TWIML, mimetype="application/xml")

@app.route("/webhook", methods=["POST"])
async def webhook():
    """Handle DTMF key presses"""
    form_data = await request.form
    digits = form_data.get("Digits")
    call_sid = form_data.get("CallSid", "Unknown")
    
    logger.info(f"DTMF received - CallSid: {call_sid}, Digits: {digits}")
    
    return Response('<?xml version="1.0" encoding="UTF-8"?><Response></Response>', 
                   mimetype="application/xml")

@app.websocket("/stream")
async def stream_ws():
    """Handle Twilio WebSocket stream"""
    await handle_call(websocket._get_current_object())

@app.route("/health", methods=["GET"])
async def health():
    """Health check endpoint"""
    return {"status": "healthy", "service": "twilio-openai-bridge"}

# ─────────────────────────────────────────────────────────────
# Run application
# ─────────────────────────────────────────────────────────────
if __name__ == "__main__":
    import hypercorn.asyncio
    from hypercorn.config import Config

    config = Config()
    config.bind = ["0.0.0.0:8000"]
    config.accesslog = "-"  # Log to stdout
    config.errorlog = "-"   # Log errors to stdout
    
    print(f"Starting server on {config.bind[0]}...")
    print("Make sure to configure your Twilio phone number webhook to point to the Voice URL above!")
    
    try:
        asyncio.run(hypercorn.asyncio.serve(app, config))
    except KeyboardInterrupt:
        print("\nShutting down server...")
    except Exception as e:
        print(f"Server error: {e}")
        traceback.print_exc()