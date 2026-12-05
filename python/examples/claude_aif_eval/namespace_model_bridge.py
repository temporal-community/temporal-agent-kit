"""Connect an isolated network namespace's loopback to its per-trial Unix socket."""

import asyncio
from pathlib import Path


async def copy(source, target):
    while data := await source.read(65536):
        target.write(data)
        await target.drain()
    if target.can_write_eof():
        target.write_eof()


async def bridge(reader, writer):
    try:
        upstream_reader, upstream_writer = await asyncio.open_unix_connection("/model.sock")
        try:
            async with asyncio.TaskGroup() as tasks:
                tasks.create_task(copy(reader, upstream_writer))
                tasks.create_task(copy(upstream_reader, writer))
        finally:
            upstream_writer.close()
    except (OSError, ExceptionGroup):
        pass
    finally:
        writer.close()


async def main():
    async with await asyncio.start_server(bridge, "127.0.0.1", 12000) as server:
        Path("/tmp/model-relay-ready").touch()
        await server.serve_forever()


if __name__ == "__main__":
    asyncio.run(main())
