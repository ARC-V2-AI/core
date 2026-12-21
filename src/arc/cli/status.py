from arc.cli.control import request_control


async def request_status():
    return await request_control("status")
