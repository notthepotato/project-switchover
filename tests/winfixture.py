# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 notthepotato and contributors
"""Build a fake Windows drive (with real registry hives) for tests."""

import json
import os
import sqlite3

from hivebuilder import REG_DWORD, REG_EXPAND_SZ, REG_SZ, write_hive

JPEG = b"\xff\xd8\xff\xe0" + b"\x00" * 200


def put(root, rel, data=b"x"):
    path = os.path.join(root, *rel.split("/"))
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as f:
        f.write(data if isinstance(data, bytes) else data.encode("utf-8"))
    return path


def wifi_xml(name, auth="WPA2PSK", key="hunter22", protected=False):
    keypart = "" if key is None else (
        f"<sharedKey><keyType>passPhrase</keyType><protected>{'true' if protected else 'false'}</protected>"
        f"<keyMaterial>{key}</keyMaterial></sharedKey>")
    return f"""<?xml version="1.0"?>
<WLANProfile xmlns="http://www.microsoft.com/networking/WLAN/profile/v1">
  <name>{name}</name>
  <SSIDConfig><SSID><hex>{name.encode().hex().upper()}</hex><name>{name}</name></SSID></SSIDConfig>
  <connectionType>ESS</connectionType><connectionMode>auto</connectionMode>
  <MSM><security><authEncryption><authentication>{auth}</authentication><encryption>AES</encryption>
  <useOneX>false</useOneX></authEncryption>{keypart}</security></MSM>
</WLANProfile>"""


def make_windows(root, user="Alex", second_user=True):
    sid = "S-1-5-21-1111-2222-3333-1001"
    write_hive(os.path.join(root, "Windows/System32/config/SOFTWARE"), {
        "Microsoft": {
            "Windows NT": {"CurrentVersion": {
                "@ProductName": (REG_SZ, "Windows 10 Pro"),
                "@CurrentBuild": (REG_SZ, "22631"),
                "@DisplayVersion": (REG_SZ, "23H2"),
                "@SystemRoot": (REG_SZ, "C:\\WINDOWS"),
                "ProfileList": {
                    "S-1-5-18": {"@ProfileImagePath": (REG_EXPAND_SZ, "%systemroot%\\system32\\config\\systemprofile")},
                    sid: {"@ProfileImagePath": (REG_EXPAND_SZ, f"C:\\Users\\{user.lower()}")},
                },
            }},
            "Windows": {"CurrentVersion": {"Uninstall": {
                "Discord": {"@DisplayName": (REG_SZ, "Discord"), "@DisplayVersion": (REG_SZ, "1.0.9")},
                "{AAA}": {"@DisplayName": (REG_SZ, "Microsoft Visual C++ 2022 X64 Minimum Runtime")},
                "{BBB}": {"@DisplayName": (REG_SZ, "Hidden thing"), "@SystemComponent": (REG_DWORD, 1)},
                "Photoshop": {"@DisplayName": (REG_SZ, "Adobe Photoshop 2025"), "@Publisher": (REG_SZ, "Adobe")},
                "KB1": {"@DisplayName": (REG_SZ, "Security Update for X"), "@ParentKeyName": (REG_SZ, "OPERATING_SYSTEMS")},
                "Weird": {"@DisplayName": (REG_SZ, "Some Obscure Tool")},
            }}},
        },
        "WOW6432Node": {"Microsoft": {"Windows": {"CurrentVersion": {"Uninstall": {
            "Steam": {"@DisplayName": (REG_SZ, "Steam")},
            "Discord dup": {"@DisplayName": (REG_SZ, "Discord")},
        }}}}},
    })
    write_hive(os.path.join(root, "Windows/System32/config/SYSTEM"), {
        "Select": {"@Current": (REG_DWORD, 1)},
        "ControlSet001": {"Control": {
            "ComputerName": {"ComputerName": {"@ComputerName": (REG_SZ, "GAMING-PC")}},
            "TimeZoneInformation": {"@TimeZoneKeyName": (REG_SZ, "Pacific Standard Time")},
            "Session Manager": {"Power": {"@HiberbootEnabled": (REG_DWORD, 1)}},
        }},
    })
    put(root, "hiberfil.sys", b"\x00" * 16)

    prof = f"Users/{user}"
    write_hive(os.path.join(root, prof, "NTUSER.DAT"), {
        "Environment": {"@OneDrive": (REG_EXPAND_SZ, f"C:\\Users\\{user}\\OneDrive")},
        "Control Panel": {
            "Desktop": {"@Wallpaper": (REG_SZ, f"C:\\Users\\{user}\\Pictures\\wall.jpg")},
            "International": {"@LocaleName": (REG_SZ, "en-US")},
        },
        "Keyboard Layout": {"Preload": {"@1": (REG_SZ, "00000409"), "@2": (REG_SZ, "00000407")}},
        "Software": {
            "Microsoft": {"Windows": {"CurrentVersion": {
                "Explorer": {"User Shell Folders": {
                    "@Personal": (REG_EXPAND_SZ, "%OneDrive%\\Documents"),
                    "@Desktop": (REG_EXPAND_SZ, "%USERPROFILE%\\Desktop"),
                    "@My Music": (REG_EXPAND_SZ, "D:\\Music"),
                }},
                "Themes": {"Personalize": {"@AppsUseLightTheme": (REG_DWORD, 0)}},
                "Uninstall": {"VSCode": {"@DisplayName": (REG_SZ, "Microsoft Visual Studio Code (User)")}},
            }}},
            "Valve": {"Steam": {"@SteamPath": (REG_SZ, "c:/program files (x86)/steam")}},
        },
    })
    # folders (Documents redirected into OneDrive; Music on another drive)
    put(root, f"{prof}/Desktop/todo.txt", "buy milk")
    put(root, f"{prof}/Desktop/desktop.ini", "[.ShellClassInfo]")
    put(root, f"{prof}/Desktop/Game.lnk", b"L\x00\x00\x00")
    put(root, f"{prof}/OneDrive/Documents/essay.docx", b"PK" + b"e" * 5000)
    put(root, f"{prof}/OneDrive/Documents/~$essay.docx", b"lock")
    put(root, f"{prof}/OneDrive/Documents/School/notes.txt", "notes")
    put(root, f"{prof}/OneDrive/Shared/photo.png", b"\x89PNG" + b"p" * 100)
    put(root, f"{prof}/Downloads/setup.exe", b"MZ" + b"d" * 3000)
    put(root, f"{prof}/Pictures/wall.jpg", JPEG)
    put(root, f"{prof}/Pictures/Trips/beach.jpg", JPEG)
    put(root, f"{prof}/Videos/clip.mp4", b"v" * 4000)
    put(root, f"{prof}/Documents/old-local.txt", "not used: Documents is redirected")
    os.symlink(os.path.join(root, prof, "OneDrive", "Documents"), os.path.join(root, prof, "My Documents"))
    # fonts
    put(root, f"{prof}/AppData/Local/Microsoft/Windows/Fonts/CoolFont.ttf", b"\x00\x01\x00\x00" + b"f" * 500)
    # wallpaper fallback copy
    put(root, f"{prof}/AppData/Roaming/Microsoft/Windows/Themes/TranscodedWallpaper", JPEG)
    # Firefox
    ff = f"{prof}/AppData/Roaming/Mozilla/Firefox"
    put(root, f"{ff}/profiles.ini",
        "[Install308046B0AF4A39CB]\nDefault=Profiles/abc123.default-release\nLocked=1\n\n"
        "[Profile0]\nName=default-release\nIsRelative=1\nPath=Profiles/abc123.default-release\nDefault=1\n\n"
        "[General]\nStartWithLastProfile=1\nVersion=2\n")
    put(root, f"{ff}/Profiles/abc123.default-release/places.sqlite", b"SQLite format 3\x00" + b"q" * 1000)
    put(root, f"{ff}/Profiles/abc123.default-release/logins.json", '{"logins": []}')
    put(root, f"{ff}/Profiles/abc123.default-release/prefs.js", 'user_pref("a", 1);')
    put(root, f"{ff}/Profiles/abc123.default-release/parent.lock", b"")
    put(root, f"{ff}/Profiles/abc123.default-release/compatibility.ini", "[Compatibility]\nLastOSABI=WINNT_x86_64-msvc\n")
    # Chrome with one named profile
    ud = f"{prof}/AppData/Local/Google/Chrome/User Data"
    put(root, f"{ud}/Local State", json.dumps({"profile": {"info_cache": {"Default": {"name": "Personal"}}}}))
    bookmarks = {"roots": {
        "bookmark_bar": {"type": "folder", "name": "Bookmarks bar", "children": [
            {"type": "url", "name": "Example & Co", "url": "https://example.com/?a=1&b=2", "date_added": "13300000000000000"},
            {"type": "folder", "name": "Dev", "children": [
                {"type": "url", "name": "Docs", "url": "https://docs.python.org"}]}]},
        "other": {"type": "folder", "name": "Other", "children": []},
        "synced": {"type": "folder", "name": "Mobile", "children": []}}}
    put(root, f"{ud}/Default/Bookmarks", json.dumps(bookmarks))
    db = os.path.join(root, *f"{ud}/Default/History".split("/"))
    con = sqlite3.connect(db)
    con.execute("create table urls(url text)")
    con.execute("insert into urls values ('https://example.com')")
    con.commit()
    con.close()
    put(root, f"{ud}/Default/Login Data", b"encrypted-with-dpapi")
    put(root, f"{ud}/Default/Cache/data_0", b"c" * 100)
    # Steam
    st = "Program Files (x86)/Steam"
    put(root, f"{st}/steamapps/libraryfolders.vdf",
        '"libraryfolders"\n{\n\t"0"\n\t{\n\t\t"path"\t\t"C:\\\\Program Files (x86)\\\\Steam"\n\t}\n'
        '\t"1"\n\t{\n\t\t"path"\t\t"E:\\\\SteamLibrary"\n\t}\n}\n')
    put(root, f"{st}/steamapps/appmanifest_620.acf",
        '"AppState"\n{\n\t"appid"\t\t"620"\n\t"name"\t\t"Portal 2"\n\t"installdir"\t\t"Portal 2"\n\t"SizeOnDisk"\t\t"9"\n}\n')
    put(root, f"{st}/steamapps/appmanifest_228980.acf",
        '"AppState"\n{\n\t"appid"\t\t"228980"\n\t"name"\t\t"Steamworks Common Redistributables"\n\t"installdir"\t\t"Steamworks Shared"\n}\n')
    put(root, f"{st}/steamapps/common/Portal 2/portal2.exe", b"MZ" + b"g" * 2000)
    put(root, f"{st}/steamapps/common/Steamworks Shared/x.exe", b"MZ")
    # other profiles that must be ignored
    put(root, "Users/Public/Documents/shared.txt", "public")
    put(root, "Users/Default/NTUSER.DAT", b"regf")
    if second_user:
        write_hive(os.path.join(root, "Users/Sam/NTUSER.DAT"), {"Software": {}})
        put(root, "Users/Sam/Documents/sam.txt", "sam's file")
    return root


def make_wifi_exports(folder):
    os.makedirs(folder, exist_ok=True)
    put(folder, "Wi-Fi-HomeNet.xml", wifi_xml("HomeNet"))
    put(folder, "Wi-Fi-Cafe.xml", wifi_xml("Cafe", auth="open", key=None))
    put(folder, "Wi-Fi-Work.xml", wifi_xml("Work", auth="WPA2", key=None))
    put(folder, "Wi-Fi-NoKey.xml", wifi_xml("NoKey", key="AAAA", protected=True))
    put(folder, "Wi-Fi-New.xml", wifi_xml("New6E", auth="WPA3SAE", key="s3cret!!"))
    return folder
