# axis_namen.py – wird von AXIS beim Start ausgeführt ([DISPLAY] USER_COMMAND_FILE).
# Zeigt im Joint-Modus (vor dem Referenzieren) Achsnamen statt Joint-Nummern:
# Positionsanzeige, Menü Maschine → Referenzieren/Referenz aufheben, Joint-Knöpfe
# im Reiter „Manual“. Reihenfolge wie in printnc.ini [KINS].

JOINT_NAMEN = ["X", "Y1", "Y2", "Z", "A"]


def _name(j):
    return JOINT_NAMEN[j] if j < len(JOINT_NAMEN) else str(j)


# 1. Positionsanzeige im Joint-Modus
def _joint_dro_format(self, s, spd, num_of_joints, limit, homed):
    posstrs = ["  %2s:% 9.4f" % (_name(j), s.joint_actual_position[j])
               for j in range(num_of_joints)]
    return limit, homed, posstrs, posstrs


MyOpengl.joint_dro_format = _joint_dro_format


# 2. Menüs Referenzieren / Referenz aufheben
#    AXIS-Einträge: "Home Joint 3 (Sequence:  0)" → "Home Z (Sequence:  0)"
def _menu_umbenennen(menu, wort):
    ende = menu.index("end")
    if ende is None:
        return
    for i in range(ende + 1):
        try:
            text = menu.entrycget(i, "label")
        except Exception:
            continue  # Trennlinie
        vorsatz = wort + " Joint "
        if not text.startswith(vorsatz):
            continue
        rest = text[len(vorsatz):]
        nummer = rest.split()[0]
        if nummer.isdigit():
            neu = wort + " " + _name(int(nummer)) + rest[len(nummer):]
            menu.entryconfigure(i, label=neu, underline=len(wort) + 1)


_menu_umbenennen(widgets.homemenu, "Home")
_menu_umbenennen(widgets.unhomemenu, "Unhome")


# 3. Joint-Auswahlknöpfe im Reiter „Manual“
for _j in range(len(JOINT_NAMEN)):
    _w = getattr(widgets, "joint_%d" % _j, None)
    if _w is not None:
        try:
            _w.configure(text=_name(_j))
        except Exception:
            pass
