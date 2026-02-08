"""
QuickNotes Relay Server — deploy on any VPS or free hosting.
Pairs connections by room ID and forwards bytes bidirectionally.
Zero-knowledge: all data is already encrypted by the clients.

Usage: python relay_server.py [--port 9876]
"""

import argparse
import asyncio
import struct

rooms: dict[bytes, tuple[asyncio.StreamReader, asyncio.StreamWriter]] = {}


async def forward(src: asyncio.StreamReader, dst: asyncio.StreamWriter):
    """Forward bytes from src to dst until EOF or error."""
    try:
        while True:
            data = await src.read(4096)
            if not data:
                break
            dst.write(data)
            await dst.drain()
    except (ConnectionError, OSError):
        pass
    finally:
        try:
            dst.close()
            await dst.wait_closed()
        except (ConnectionError, OSError):
            pass


async def handle_client(reader: asyncio.StreamReader, writer: asyncio.StreamWriter):
    peer_info = writer.get_extra_info("peername", ("?", "?"))
    try:
        # First frame: 4-byte length + room ID
        header = await asyncio.wait_for(reader.readexactly(4), timeout=30)
        length = struct.unpack("!I", header)[0]
        if length > 256:
            writer.close()
            return
        room_id = await asyncio.wait_for(reader.readexactly(length), timeout=30)
    except (asyncio.TimeoutError, asyncio.IncompleteReadError, ConnectionError):
        try:
            writer.close()
        except Exception:
            pass
        return

    if room_id in rooms:
        # Partner is waiting — pair them
        partner_reader, partner_writer = rooms.pop(room_id)
        # Forward bidirectionally
        await asyncio.gather(
            forward(reader, partner_writer),
            forward(partner_reader, writer),
        )
    else:
        # First one in the room — wait for partner
        rooms[room_id] = (reader, writer)
        # Wait until this connection is consumed or dropped
        try:
            while room_id in rooms:
                await asyncio.sleep(1)
                # Check if client disconnected while waiting
                if reader.at_eof():
                    rooms.pop(room_id, None)
                    try:
                        writer.close()
                    except Exception:
                        pass
                    return
        except (ConnectionError, OSError):
            rooms.pop(room_id, None)


async def main(port: int):
    server = await asyncio.start_server(handle_client, "0.0.0.0", port)
    addrs = ", ".join(str(s.getsockname()) for s in server.sockets)
    print(f"Relay server listening on {addrs}")
    async with server:
        await server.serve_forever()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="QuickNotes Relay Server")
    parser.add_argument("--port", type=int, default=9876)
    args = parser.parse_args()
    asyncio.run(main(args.port))
