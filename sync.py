"""
QuickNotes P2P Sync Module
- Crypto: Curve25519 + XSalsa20-Poly1305 via PyNaCl
- Protocol: Length-prefixed JSON frames over TCP
- Networking: asyncio event loop in background thread
- NAT traversal: Direct TCP → UPnP → Relay fallback
"""

import asyncio
import base64
import hashlib
import json
import logging
import os
import struct
import threading

from nacl.public import Box, PrivateKey, PublicKey

log = logging.getLogger("quicknotes.sync")

SYNC_PORT = 21987
PING_INTERVAL = 30
PONG_TIMEOUT = 10
DIRECT_CONNECT_TIMEOUT = 15
MAX_FRAME_SIZE = 16 * 1024 * 1024  # 16 MB


# ── Crypto ────────────────────────────────────────────────────────────

def generate_identity():
    """Generate Curve25519 keypair. Returns (public_key, secret_key) as raw bytes."""
    secret = PrivateKey.generate()
    return bytes(secret.public_key), bytes(secret)


def load_or_create_identity(config):
    """Load existing keys from config or generate new ones. Returns (pub, sec) bytes."""
    pub_b64 = config.get("identity_key_public")
    sec_b64 = config.get("identity_key_secret")
    if pub_b64 and sec_b64:
        return base64.b64decode(pub_b64), base64.b64decode(sec_b64)
    pub, sec = generate_identity()
    config["identity_key_public"] = base64.b64encode(pub).decode()
    config["identity_key_secret"] = base64.b64encode(sec).decode()
    return pub, sec


def encrypt_message(plaintext: bytes, my_secret: bytes, their_public: bytes) -> bytes:
    """Encrypt with NaCl Box (Curve25519 + XSalsa20-Poly1305)."""
    box = Box(PrivateKey(my_secret), PublicKey(their_public))
    return box.encrypt(plaintext)


def decrypt_message(ciphertext: bytes, my_secret: bytes, their_public: bytes) -> bytes:
    """Decrypt with NaCl Box."""
    box = Box(PrivateKey(my_secret), PublicKey(their_public))
    return box.decrypt(ciphertext)


def public_key_to_device_code(pub_bytes: bytes) -> str:
    """First 6 chars of base32-encoded public key (human-friendly identifier)."""
    return base64.b32encode(pub_bytes).decode()[:6].upper()


def device_code_matches(pub_bytes: bytes, code: str) -> bool:
    """Check if a public key matches a given device code prefix."""
    return public_key_to_device_code(pub_bytes) == code.upper()


# ── Wire Format ───────────────────────────────────────────────────────

async def send_frame(writer: asyncio.StreamWriter, data: bytes):
    """Send a length-prefixed frame."""
    writer.write(struct.pack("!I", len(data)))
    writer.write(data)
    await writer.drain()


async def recv_frame(reader: asyncio.StreamReader) -> bytes:
    """Receive a length-prefixed frame. Returns payload bytes."""
    header = await reader.readexactly(4)
    length = struct.unpack("!I", header)[0]
    if length > MAX_FRAME_SIZE:
        raise ValueError(f"Frame too large: {length}")
    return await reader.readexactly(length)


async def send_json(writer: asyncio.StreamWriter, obj: dict):
    """Send a JSON object as a plaintext frame."""
    await send_frame(writer, json.dumps(obj).encode())


async def recv_json(reader: asyncio.StreamReader) -> dict:
    """Receive a plaintext JSON frame."""
    data = await recv_frame(reader)
    return json.loads(data.decode())


async def send_encrypted(writer: asyncio.StreamWriter, obj: dict,
                         my_secret: bytes, their_public: bytes):
    """Send an encrypted JSON frame."""
    plaintext = json.dumps(obj).encode()
    ciphertext = encrypt_message(plaintext, my_secret, their_public)
    await send_frame(writer, ciphertext)


async def recv_encrypted(reader: asyncio.StreamReader,
                         my_secret: bytes, their_public: bytes) -> dict:
    """Receive and decrypt a JSON frame."""
    ciphertext = await recv_frame(reader)
    plaintext = decrypt_message(ciphertext, my_secret, their_public)
    return json.loads(plaintext.decode())


# ── Note Merging ──────────────────────────────────────────────────────

def merge_notes(local_notes: list, remote_notes: list) -> list:
    """Merge two note lists using last-write-wins per note ID."""
    by_id = {}

    for note in local_notes:
        by_id[note["id"]] = note

    for remote in remote_notes:
        nid = remote["id"]
        if nid not in by_id:
            by_id[nid] = remote
        else:
            local = by_id[nid]
            local_time = local.get("deleted_at") or local["updated_at"]
            remote_time = remote.get("deleted_at") or remote["updated_at"]
            if remote_time > local_time:
                by_id[nid] = remote

    return list(by_id.values())


def merge_single_note(notes: list, remote_note: dict) -> bool:
    """Merge a single remote note into the local list. Returns True if local list changed."""
    nid = remote_note["id"]
    for i, local in enumerate(notes):
        if local["id"] == nid:
            local_time = local.get("deleted_at") or local["updated_at"]
            remote_time = remote_note.get("deleted_at") or remote_note["updated_at"]
            if remote_time > local_time:
                notes[i] = remote_note
                return True
            return False
    # New note from peer
    notes.append(remote_note)
    return True


# ── UPnP ──────────────────────────────────────────────────────────────

def try_upnp_mapping(port: int = SYNC_PORT):
    """Attempt UPnP port mapping. Returns external IP on success, None on failure."""
    try:
        import miniupnpc
        u = miniupnpc.UPnP()
        u.discoverdelay = 2000
        u.discover()
        u.selectigd()
        u.addportmapping(port, "TCP", u.lanaddr, port, "QuickNotes Sync", "")
        return u.externalipaddress()
    except Exception:
        return None


def remove_upnp_mapping(port: int = SYNC_PORT):
    """Remove UPnP port mapping."""
    try:
        import miniupnpc
        u = miniupnpc.UPnP()
        u.discoverdelay = 2000
        u.discover()
        u.selectigd()
        u.deleteportmapping(port, "TCP")
    except Exception:
        pass


# ── Room ID for Relay ─────────────────────────────────────────────────

def compute_room_id(pub_a: bytes, pub_b: bytes) -> bytes:
    """Derive relay room ID from two public keys."""
    keys = sorted([pub_a, pub_b])
    return hashlib.sha256(keys[0] + keys[1]).digest()[:8]


# ── Sync Manager ──────────────────────────────────────────────────────

class SyncManager:
    """Manages P2P sync in a background asyncio thread."""

    def __init__(self, config, get_notes, set_notes, save_config, ui_callback):
        """
        Args:
            config: sync_config dict (mutable, shared with app)
            get_notes: callable returning current notes list
            set_notes: callable accepting new notes list
            save_config: callable to persist sync_config
            ui_callback: callable(action, data) invoked via root.after for UI updates
        """
        self.config = config
        self._get_notes = get_notes
        self._set_notes = set_notes
        self._save_config = save_config
        self._ui_callback = ui_callback

        self._pub, self._sec = load_or_create_identity(config)
        self._save_config(config)

        self._peer_pub: bytes | None = None
        peer_b64 = config.get("peer_public_key")
        if peer_b64:
            self._peer_pub = base64.b64decode(peer_b64)

        self._loop: asyncio.AbstractEventLoop | None = None
        self._thread: threading.Thread | None = None
        self._writer: asyncio.StreamWriter | None = None
        self._reader: asyncio.StreamReader | None = None
        self._connected = False
        self._running = False
        self._server: asyncio.base_events.Server | None = None
        self._connection_lock = asyncio.Lock() if False else None  # created in loop
        self._connect_task = None
        self._listen_task = None
        self._keepalive_task = None
        self._relay_task = None
        self._upnp_ip: str | None = None
        self._backoff = 5

    @property
    def is_connected(self) -> bool:
        return self._connected

    @property
    def device_code(self) -> str:
        return public_key_to_device_code(self._pub)

    @property
    def external_ip(self) -> str | None:
        return self._upnp_ip

    def start(self):
        if self._running:
            return
        self._running = True
        self._loop = asyncio.new_event_loop()
        self._connection_lock = asyncio.Lock()
        self._thread = threading.Thread(target=self._run_loop, daemon=True, name="sync")
        self._thread.start()

    def stop(self):
        self._running = False
        if self._loop and self._loop.is_running():
            self._loop.call_soon_threadsafe(self._loop.stop)
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=3)
        remove_upnp_mapping()

    def _run_loop(self):
        asyncio.set_event_loop(self._loop)
        try:
            self._loop.run_until_complete(self._main())
        except Exception:
            log.exception("Sync loop crashed")

    async def _main(self):
        # Try UPnP
        self._upnp_ip = await self._loop.run_in_executor(None, try_upnp_mapping)
        if self._upnp_ip:
            log.info(f"UPnP: external IP {self._upnp_ip}")

        tasks = [
            asyncio.ensure_future(self._listen()),
            asyncio.ensure_future(self._connect_loop()),
        ]
        try:
            await asyncio.gather(*tasks)
        except asyncio.CancelledError:
            pass

    # ── Listener ──────────────────────────────────────────────────

    async def _listen(self):
        try:
            self._server = await asyncio.start_server(
                self._handle_incoming, "0.0.0.0", SYNC_PORT
            )
            log.info(f"Listening on port {SYNC_PORT}")
            async with self._server:
                await self._server.serve_forever()
        except OSError as e:
            log.warning(f"Could not listen on {SYNC_PORT}: {e}")

    async def _handle_incoming(self, reader: asyncio.StreamReader,
                               writer: asyncio.StreamWriter):
        """Handle an incoming TCP connection."""
        try:
            peer_pub = await self._do_handshake(reader, writer, is_initiator=False)
            if peer_pub is None:
                writer.close()
                return
            # Dedup: if already connected, decide who keeps connection
            if self._connected:
                if self._pub < peer_pub:
                    # We keep our outbound, reject this inbound
                    writer.close()
                    return
                else:
                    # Drop our outbound, accept this inbound
                    await self._drop_connection()
            await self._on_connected(reader, writer, peer_pub)
        except Exception:
            log.exception("Incoming connection failed")
            try:
                writer.close()
            except Exception:
                pass

    # ── Connector ─────────────────────────────────────────────────

    async def _connect_loop(self):
        """Repeatedly try to connect to peer until stopped."""
        while self._running:
            has_peer = self._peer_pub or self.config.get("peer_code")
            if self._connected or not has_peer:
                await asyncio.sleep(2)
                continue

            peer_addr = self.config.get("peer_address")
            connected = False

            # Tier 1: Direct TCP
            if peer_addr:
                connected = await self._try_direct(peer_addr)

            # Tier 3: Relay fallback
            if not connected and self._peer_pub:
                relay_addr = self.config.get("relay_address")
                if relay_addr:
                    connected = await self._try_relay(relay_addr)

            if not connected:
                wait = min(self._backoff, 60)
                self._backoff = min(self._backoff * 2, 60)
                await asyncio.sleep(wait)

    async def _try_direct(self, peer_addr: str) -> bool:
        """Try direct TCP connection to peer."""
        host = peer_addr
        port = SYNC_PORT
        if ":" in peer_addr:
            parts = peer_addr.rsplit(":", 1)
            host = parts[0]
            try:
                port = int(parts[1])
            except ValueError:
                port = SYNC_PORT

        try:
            reader, writer = await asyncio.wait_for(
                asyncio.open_connection(host, port),
                timeout=DIRECT_CONNECT_TIMEOUT,
            )
            peer_pub = await self._do_handshake(reader, writer, is_initiator=True)
            if peer_pub is None:
                writer.close()
                return False
            # Dedup
            if self._connected:
                if self._pub < peer_pub:
                    # Keep this outbound
                    await self._drop_connection()
                else:
                    writer.close()
                    return False
            await self._on_connected(reader, writer, peer_pub)
            return True
        except (OSError, asyncio.TimeoutError):
            log.debug(f"Direct connect to {host}:{port} failed")
            return False

    async def _try_relay(self, relay_addr: str) -> bool:
        """Connect through relay server."""
        host = relay_addr
        port = 9876
        if ":" in relay_addr:
            parts = relay_addr.rsplit(":", 1)
            host = parts[0]
            try:
                port = int(parts[1])
            except ValueError:
                port = 9876

        try:
            reader, writer = await asyncio.wait_for(
                asyncio.open_connection(host, port),
                timeout=10,
            )
            # Send room ID
            room_id = compute_room_id(self._pub, self._peer_pub)
            writer.write(struct.pack("!I", len(room_id)))
            writer.write(room_id)
            await writer.drain()

            # Wait for relay to pair us (partner connects)
            # Then do handshake over the relayed connection
            peer_pub = await asyncio.wait_for(
                self._do_handshake(reader, writer, is_initiator=True),
                timeout=60,
            )
            if peer_pub is None:
                writer.close()
                return False

            if self._connected:
                writer.close()
                return False

            await self._on_connected(reader, writer, peer_pub)
            return True
        except (OSError, asyncio.TimeoutError):
            log.debug(f"Relay connect to {host}:{port} failed")
            return False

    # ── Handshake ─────────────────────────────────────────────────

    async def _do_handshake(self, reader, writer, is_initiator: bool):
        """Perform HELLO/VERIFY handshake. Returns peer's public key bytes or None."""
        # Send HELLO
        await send_json(writer, {
            "type": "HELLO",
            "public_key": base64.b64encode(self._pub).decode(),
        })

        # Receive HELLO
        msg = await asyncio.wait_for(recv_json(reader), timeout=10)
        if msg.get("type") != "HELLO":
            return None
        peer_pub = base64.b64decode(msg["public_key"])

        # Verify peer matches our expected peer (if we have one configured)
        if self._peer_pub and peer_pub != self._peer_pub:
            # Check if it matches the device code at least
            peer_code = self.config.get("peer_code", "")
            if peer_code and not device_code_matches(peer_pub, peer_code):
                log.warning("Peer public key does not match expected device code")
                return None
            # Update stored full public key
            self._peer_pub = peer_pub
            self.config["peer_public_key"] = base64.b64encode(peer_pub).decode()
            self._save_config(self.config)
        elif not self._peer_pub:
            # First connection — verify against device code
            peer_code = self.config.get("peer_code", "")
            if peer_code and not device_code_matches(peer_pub, peer_code):
                log.warning("Peer public key does not match entered device code")
                return None
            self._peer_pub = peer_pub
            self.config["peer_public_key"] = base64.b64encode(peer_pub).decode()
            self._save_config(self.config)

        # Send VERIFY (encrypted nonce to prove key ownership)
        nonce = os.urandom(32)
        await send_encrypted(writer, {
            "type": "VERIFY",
            "nonce": base64.b64encode(nonce).decode(),
        }, self._sec, peer_pub)

        # Receive VERIFY
        try:
            verify_msg = await asyncio.wait_for(
                recv_encrypted(reader, self._sec, peer_pub), timeout=10
            )
            if verify_msg.get("type") != "VERIFY":
                return None
        except Exception:
            log.warning("VERIFY decryption failed — peer does not own claimed key")
            return None

        return peer_pub

    # ── Connection Lifecycle ──────────────────────────────────────

    async def _on_connected(self, reader, writer, peer_pub):
        """Called when a connection is authenticated."""
        async with self._connection_lock:
            self._reader = reader
            self._writer = writer
            self._peer_pub = peer_pub
            self._connected = True
            self._backoff = 5

        self._notify_ui("status", "syncing")

        # Initial sync
        try:
            await self._initial_sync(reader, writer, peer_pub)
        except Exception:
            log.exception("Initial sync failed")
            await self._drop_connection()
            return

        self._notify_ui("status", "synced")

        # Message loop + keepalive
        ka = asyncio.ensure_future(self._keepalive(writer, peer_pub))
        try:
            await self._message_loop(reader, writer, peer_pub)
        except Exception:
            log.debug("Connection lost")
        finally:
            ka.cancel()
            await self._drop_connection()

    async def _drop_connection(self):
        async with self._connection_lock:
            self._connected = False
            if self._writer:
                try:
                    self._writer.close()
                    await self._writer.wait_closed()
                except Exception:
                    pass
                self._writer = None
                self._reader = None
        self._notify_ui("status", "offline")

    # ── Initial Sync ──────────────────────────────────────────────

    async def _initial_sync(self, reader, writer, peer_pub):
        """Exchange full note lists and merge."""
        # Send our notes
        notes = self._get_notes()
        await send_encrypted(writer, {
            "type": "SYNC_RESPONSE",
            "notes": notes,
        }, self._sec, peer_pub)

        # Send sync request
        await send_encrypted(writer, {
            "type": "SYNC_REQUEST",
        }, self._sec, peer_pub)

        # Read messages until we get SYNC_RESPONSE
        for _ in range(10):  # safety limit
            msg = await asyncio.wait_for(
                recv_encrypted(reader, self._sec, peer_pub), timeout=30
            )
            if msg["type"] == "SYNC_RESPONSE":
                remote_notes = msg["notes"]
                local_notes = self._get_notes()
                merged = merge_notes(local_notes, remote_notes)
                self._set_notes(merged)
                self._notify_ui("notes_updated", None)
                return
            elif msg["type"] == "SYNC_REQUEST":
                # Peer is also requesting — we already sent our notes above
                continue
            elif msg["type"] == "PING":
                await send_encrypted(writer, {"type": "PONG"}, self._sec, peer_pub)
            # Ignore other messages during initial sync

    # ── Message Loop ──────────────────────────────────────────────

    async def _message_loop(self, reader, writer, peer_pub):
        """Process incoming messages after initial sync."""
        while self._running and self._connected:
            try:
                msg = await asyncio.wait_for(
                    recv_encrypted(reader, self._sec, peer_pub),
                    timeout=PING_INTERVAL + PONG_TIMEOUT + 5,
                )
            except asyncio.TimeoutError:
                log.debug("Message timeout — connection may be dead")
                return
            except (asyncio.IncompleteReadError, ConnectionError):
                return

            msg_type = msg.get("type")

            if msg_type == "NOTE_UPDATE":
                note = msg["note"]
                notes = self._get_notes()
                if merge_single_note(notes, note):
                    self._set_notes(notes)
                    self._notify_ui("notes_updated", None)

            elif msg_type == "NOTE_DELETE":
                tombstone = {
                    "id": msg["note_id"],
                    "content": "",
                    "created_at": "",
                    "updated_at": msg["deleted_at"],
                    "deleted_at": msg["deleted_at"],
                }
                notes = self._get_notes()
                if merge_single_note(notes, tombstone):
                    self._set_notes(notes)
                    self._notify_ui("notes_updated", None)

            elif msg_type == "SYNC_REQUEST":
                notes = self._get_notes()
                await send_encrypted(writer, {
                    "type": "SYNC_RESPONSE",
                    "notes": notes,
                }, self._sec, peer_pub)

            elif msg_type == "SYNC_RESPONSE":
                remote_notes = msg["notes"]
                local_notes = self._get_notes()
                merged = merge_notes(local_notes, remote_notes)
                self._set_notes(merged)
                self._notify_ui("notes_updated", None)

            elif msg_type == "PING":
                await send_encrypted(writer, {"type": "PONG"}, self._sec, peer_pub)

            elif msg_type == "PONG":
                pass  # Keepalive response — all good

    # ── Keepalive ─────────────────────────────────────────────────

    async def _keepalive(self, writer, peer_pub):
        """Send periodic pings."""
        try:
            while self._running and self._connected:
                await asyncio.sleep(PING_INTERVAL)
                if self._connected and self._writer:
                    try:
                        await send_encrypted(writer, {"type": "PING"},
                                             self._sec, peer_pub)
                    except Exception:
                        return
        except asyncio.CancelledError:
            pass

    # ── Send Methods (called from UI thread) ──────────────────────

    def send_update(self, note: dict):
        """Send a note update to the peer. Called from the main/UI thread."""
        if not self._connected or not self._loop:
            return
        asyncio.run_coroutine_threadsafe(
            self._send_update_async(note), self._loop
        )

    def send_delete(self, note_id: str, deleted_at: str):
        """Send a note deletion to the peer. Called from the main/UI thread."""
        if not self._connected or not self._loop:
            return
        asyncio.run_coroutine_threadsafe(
            self._send_delete_async(note_id, deleted_at), self._loop
        )

    async def _send_update_async(self, note: dict):
        if self._writer and self._peer_pub:
            try:
                await send_encrypted(self._writer, {
                    "type": "NOTE_UPDATE",
                    "note": note,
                }, self._sec, self._peer_pub)
            except Exception:
                log.debug("Failed to send NOTE_UPDATE")

    async def _send_delete_async(self, note_id: str, deleted_at: str):
        if self._writer and self._peer_pub:
            try:
                await send_encrypted(self._writer, {
                    "type": "NOTE_DELETE",
                    "note_id": note_id,
                    "deleted_at": deleted_at,
                }, self._sec, self._peer_pub)
            except Exception:
                log.debug("Failed to send NOTE_DELETE")

    # ── UI Notification ───────────────────────────────────────────

    def _notify_ui(self, action: str, data):
        """Thread-safe callback to the UI."""
        try:
            self._ui_callback(action, data)
        except Exception:
            pass

    # ── Pairing ───────────────────────────────────────────────────

    def set_peer(self, peer_code: str, peer_address: str):
        """Configure peer info and trigger connection. Called from UI thread."""
        self.config["peer_code"] = peer_code.strip().upper()
        self.config["peer_address"] = peer_address.strip()
        self.config["peer_public_key"] = None  # Will be set during handshake
        self._peer_pub = None
        self._save_config(self.config)
        # Force reconnect attempt
        self._backoff = 1

    def disconnect_peer(self):
        """Clear peer config and drop connection. Called from UI thread."""
        self.config["peer_code"] = ""
        self.config["peer_address"] = ""
        self.config["peer_public_key"] = None
        self._peer_pub = None
        self._save_config(self.config)
        if self._loop and self._connected:
            asyncio.run_coroutine_threadsafe(self._drop_connection(), self._loop)
