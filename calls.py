import asyncio
import msvcrt  # Windows-only: check for a key press without blocking

from dotenv import load_dotenv
from livekit import api

load_dotenv()


async def _find_call(lkapi):
    rooms = await lkapi.room.list_rooms(api.ListRoomsRequest())
    for r in rooms.rooms:
        if not r.name.startswith("pre"):
            continue
        parts = await lkapi.room.list_participants(
            api.ListParticipantsRequest(room=r.name)
        )
        for p in parts.participants:
            if p.identity.startswith("sip_"):
                status = p.attributes.get("sip.callStatus", "")
                if status in ("ringing", "active"):
                    return r.name, p.attributes.get("sip.phoneNumber", p.identity), status
    return None


async def find_call(lkapi):
    try:
        return await _find_call(lkapi)
    except Exception as e:
        if "not_found" not in str(e):  # a room vanishing mid-lookup is normal
            print(f"(lookup failed, retrying: {e})")
        return None


def enter_pressed() -> bool:
    pressed = False
    while msvcrt.kbhit():
        if msvcrt.getwch() in ("\r", "\n"):
            pressed = True
    return pressed


async def wait_enter_or_end(lkapi, room, ok_states):
    """Return True if Enter was pressed, False if the call ended first."""
    enter_pressed()  # discard stray key presses
    loop = asyncio.get_running_loop()
    misses, last_check = 0, 0.0
    while True:
        if enter_pressed():
            return True
        if loop.time() - last_check > 1.0:
            last_check = loop.time()
            call = await find_call(lkapi)
            if call and call[0] == room and call[2] in ok_states:
                misses = 0
            else:
                misses += 1
                if misses >= 2:  # two misses in a row = really gone
                    return False
        await asyncio.sleep(0.1)


async def main():
    lkapi = api.LiveKitAPI()
    print("Waiting for incoming calls... (Ctrl+C to quit)")
    try:
        while True:
            call = await find_call(lkapi)
            if not call or call[2] != "ringing":
                await asyncio.sleep(1.5)
                continue

            room, number, _ = call
            print(f"\nIncoming call from {number}")
            print("Press Enter to ANSWER...")
            if not await wait_enter_or_end(lkapi, room, ("ringing",)):
                print("The caller hung up before you answered.\n")
                continue

            try:
                await lkapi.room.update_room_metadata(
                    api.UpdateRoomMetadataRequest(room=room, metadata="answer")
                )
            except Exception as e:
                print(f"Could not answer: {e}\n")
                continue

            for _ in range(10):
                await asyncio.sleep(0.5)
                now = await find_call(lkapi)
                if now and now[2] == "active":
                    break
            else:
                print("Warning: the call did not become active.")

            print("Call is live. Press Enter to HANG UP...")
            if await wait_enter_or_end(lkapi, room, ("active",)):
                ended_by = "You hung up"
            else:
                ended_by = "The caller hung up"
            try:
                await lkapi.room.delete_room(api.DeleteRoomRequest(room=room))
            except Exception:
                pass  # room already closed
            print(f"{ended_by}. Call ended.\n")
    finally:
        await lkapi.aclose()


if __name__ == "__main__":
    asyncio.run(main())