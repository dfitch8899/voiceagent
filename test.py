import os, aiohttp, asyncio, json

OPENAI_API_KEY = os.getenv("OPENAI_API_KEY")

async def test_realtime():
    url = "wss://api.openai.com/v1/realtime?model=gpt-4o-realtime-preview-2024-12-17"
    async with aiohttp.ClientSession() as session:
        async with session.ws_connect(url, headers={"Authorization": f"Bearer {OPENAI_API_KEY}",
                                                   "OpenAI-Beta": "realtime=v1"}) as ws:
            await ws.send_json({"type": "session.update", "session": {"voice": "verse"}})
            msg = await ws.receive()
            print(msg.data)

asyncio.run(test_realtime())
