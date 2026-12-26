import unittest
from pathlib import Path
from unittest.mock import AsyncMock

from telethon import types
from todos_telegram.client import MAX_ATTACHMENT_BYTES, download_attachment, serialize_message


def message(media):
    return types.Message(id=42, peer_id=types.PeerUser(200), media=media, message="caption")


def document(mime="application/pdf", size=4, *attributes):
    name = types.DocumentAttributeFilename("../../unsafe.exe")
    return types.MessageMediaDocument(document=types.Document(
        1, 2, b"", None, mime, size, 1, [name, *attributes],
    ))


class AttachmentTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.client = AsyncMock()
        self.client.get_input_entity.return_value = types.PeerUser(200)

    async def test_download_and_metadata(self):
        photo = types.MessageMediaPhoto(photo=types.Photo(
            1, 2, b"", None, [types.PhotoSize("x", 2, 2, 4)], 1,
            video_sizes=[types.VideoSize("v", 2, 2, 8)],
        ))
        cases = [
            (photo, "photo", ".jpg"),
            (document("video/mp4", 4, types.DocumentAttributeVideo(1, 2, 2)), "video", ".mp4"),
            (document("audio/ogg", 4, types.DocumentAttributeAudio(1, voice=True)), "voice", ".ogg"),
            (document(), "document", ".pdf"),
        ]
        for media, kind, suffix in cases:
            with self.subTest(kind=kind):
                item = message(media)
                self.client.get_messages.return_value = item
                self.assertEqual(serialize_message(item)["attachment"]["kind"], kind)

                async def write(msg, *, file, thumb, progress_callback):
                    self.assertIs(msg, item)
                    self.assertEqual(thumb, "x" if kind == "photo" else None)
                    file.write(b"data")
                    progress_callback(4, 4)

                self.client.download_media.side_effect = write
                result = await download_attachment(self.client, "200", 42)
                path = Path(result["path"])
                self.addCleanup(path.unlink)
                self.assertEqual(path.suffix, suffix)
                self.assertEqual(path.read_bytes(), b"data")
                self.assertEqual(path.stat().st_mode & 0o077, 0)

    async def test_reject_before_download(self):
        wrong_chat = types.Message(id=42, peer_id=types.PeerUser(300), media=document())
        wrong_id = message(document())
        wrong_id.id = 43
        protected = message(document())
        protected.noforwards = True
        ephemeral = message(document())
        ephemeral.media.ttl_seconds = 10
        for item in (wrong_chat, wrong_id, protected, ephemeral, message(None),
                     message(document(size=MAX_ATTACHMENT_BYTES + 1))):
            self.client.get_messages.return_value = item
            with self.assertRaises(ValueError):
                await download_attachment(self.client, "200", 42)
        self.client.download_media.assert_not_awaited()

    async def test_partial_download_removed(self):
        self.client.get_messages.return_value = message(document())
        paths = []

        async def write(msg, *, file, **kwargs):
            paths.append(Path(file.name))
            file.write(b"x")

        self.client.download_media.side_effect = write
        with self.assertRaises(ValueError):
            await download_attachment(self.client, "200", 42)
        self.assertFalse(paths[0].exists())
