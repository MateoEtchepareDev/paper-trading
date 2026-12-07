import argparse
import asyncio

from pt_protocol.address import parse_address
from pt_sandbox.server import start_server


async def _serve(listen: str) -> None:
    server = await start_server(parse_address(listen))
    async with server:
        await server.serve_forever()


def main() -> None:
    parser = argparse.ArgumentParser(prog="pt_sandbox")
    parser.add_argument("--listen", required=True, help="unix:/path or tcp:host:port")
    args = parser.parse_args()
    asyncio.run(_serve(args.listen))


if __name__ == "__main__":
    main()
