"""Publish only the two medication menus to an existing LINE channel."""
import os
from pathlib import Path
import struct

from .patient_richmenu import MENU_DEFINITIONS, find_patient_image_dir
from .richmenu_common import API_BASE, CHANNEL_ACCESS_TOKEN, _request, create_rich_menu_set


def main():
    if os.getenv("MED_REMINDERS_ENABLED") != "true":
        raise SystemExit("Enable and verify the reminder service before publishing menus.")
    directory = find_patient_image_dir()
    subset = {key: MENU_DEFINITIONS[key] for key in ("med_manage", "my_medication")}
    for definition in subset.values():
        with (Path(directory) / definition["image"]).open("rb") as image:
            header = image.read(24)
        if header[:8] != b"\x89PNG\r\n\x1a\n" or struct.unpack(">II", header[16:24]) != (2500, 1686):
            raise ValueError("Expected 2500x1686 PNG")
    headers = {"Authorization": "Bearer "+CHANNEL_ACCESS_TOKEN}

    def alias_id(name):
        return _request("GET", API_BASE+"/richmenu/alias/"+name, headers=headers).json()["richMenuId"]

    alias_id("elder_main")
    print("Previous elder_my_medication:", alias_id("elder_my_medication"))
    # Publish the destination first. The existing home already targets elder_my_medication.
    ids = create_rich_menu_set("elderly", directory, subset)
    for key, definition in subset.items():
        if alias_id(definition["alias"]) != ids[key]:
            raise RuntimeError("Alias verification failed: "+key)
    print("Medication menus verified")


if __name__ == "__main__":
    main()
