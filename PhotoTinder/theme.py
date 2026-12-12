"""Rounded ttk theme: keeps native keyboard behavior, with no new dependencies."""
from tkinter import ttk

from PIL import Image, ImageDraw, ImageTk

BG = "#0b1120"
PANEL = "#141e30"
CARD = "#1c2940"
TEXT = "#eef4ff"
MUTED = "#acbad0"
ACCENT = "#60a5fa"
RATIOS = ("Cualquiera", "1:1", "4:3", "3:4", "16:9", "9:16",
          "3:2", "2:3", "21:9")


def apply_theme(root):
    style = ttk.Style(root)
    style.theme_use("clam")
    root.configure(background=BG)
    root.option_add("*TCombobox*Listbox.background", CARD)
    root.option_add("*TCombobox*Listbox.foreground", TEXT)
    root.option_add("*TCombobox*Listbox.selectBackground", "#28588d")
    root.option_add("*TCombobox*Listbox.selectForeground", TEXT)
    root.option_add("*TCombobox*Listbox.font", ("Segoe UI", 10))
    # ttk stretches the center, preserving the antialiased rounded corners.
    # Keep image references on the interpreter's owner for its entire lifetime.
    images = root._theme_images = []

    def tile(fill, outside, outline=None, radius=12):
        # A generous center avoids thousands of tiny tiled image fragments
        # when ttk draws a full-window surface on Windows.
        scale, size = 3, 80
        image = Image.new("RGB", (size * scale, size * scale), outside)
        draw = ImageDraw.Draw(image)
        draw.rounded_rectangle((scale, scale, (size - 1) * scale, (size - 1) * scale),
                               radius=radius * scale, fill=fill,
                               outline=outline or fill, width=scale)
        image = image.resize((size, size), Image.Resampling.LANCZOS)
        photo = ImageTk.PhotoImage(image, master=root)
        images.append(photo)
        return photo

    style.configure(".", font=("Segoe UI", 10), background=PANEL, foreground=TEXT)
    style.configure("TFrame", background=PANEL)
    style.configure("TLabel", background=PANEL, foreground=TEXT)
    style.configure("Muted.TLabel", foreground=MUTED)
    style.configure("Title.TLabel", font=("Segoe UI", 26, "bold"))
    style.configure("TCheckbutton", background=PANEL, foreground=TEXT, padding=(0, 5))
    style.map("TCheckbutton", background=[("active", PANEL)],
              foreground=[("disabled", MUTED)])
    style.configure("TButton", padding=(14, 9), font=("Segoe UI", 10, "bold"),
                    foreground=TEXT, anchor="center")
    for prefix, color, hover, pressed, outside in (
            ("", "#293d59", "#354f73", "#20314b", PANEL),
            ("Card.", "#293d59", "#354f73", "#20314b", CARD),
            ("Choose.", "#087f68", "#099c7e", "#066553", PANEL),
            ("Primary.", "#245fb8", "#2e74d6", "#1b4a92", PANEL)):
        normal = tile(color, outside)
        disabled = tile("#202c40", outside)
        active = tile(hover, outside)
        down = tile(pressed, outside)
        focus = tile(color, outside, ACCENT)
        element = prefix + "Rounded.button"
        style.element_create(element, "image", normal,
                             ("disabled", disabled), ("pressed", down),
                             ("active", active), ("focus", focus),
                             border=14, padding=0, width=28, height=28, sticky="nsew")
        style.layout(prefix + "TButton", [(element, {"sticky": "nsew", "children": [
            ("Button.padding", {"sticky": "nsew", "children": [
                ("Button.label", {"sticky": "nsew"})]})]})])
        style.map(prefix + "TButton", foreground=[("disabled", "#8291a8")])
    style.configure("Choose.TButton", padding=(16, 10))
    style.configure("Primary.TButton", padding=(16, 10))
    for name in ("Review.TButton", "Review.Choose.TButton", "Review.Primary.TButton"):
        style.configure(name, padding=(10, 5))
    style.configure("Rescue.Card.TButton", padding=(8, 2), font=("Segoe UI", 9, "bold"))
    style.configure("Review.Title.TLabel", font=("Segoe UI", 13, "bold"))

    for name, inside, outside in (("Round", PANEL, BG), ("Card", CARD, PANEL)):
        element = name + ".surface"
        style.element_create(element, "image", tile(inside, outside, radius=16),
                             border=18, padding=0, width=36, height=36, sticky="nsew")
        style.layout(name + ".TFrame", [(element, {"sticky": "nsew"})])
        style.configure(name + ".TFrame", background=inside, padding=18)
    style.configure("Card.TLabel", background=CARD, foreground=TEXT)

    for widget in ("Entry", "Combobox"):
        element = "Rounded." + widget + ".field"
        style.element_create(element, "image", tile(CARD, PANEL, "#415572", radius=9),
                             ("disabled", tile("#202c40", PANEL)),
                             ("focus", tile(CARD, PANEL, ACCENT, radius=9)),
                             border=11, padding=0, width=22, height=22, sticky="nsew")
        # Preserve ttk's textarea, padding and combobox arrow/input bindings.
        layout = style.layout("T" + widget)
        layout[0] = (element, layout[0][1])
        style.layout("T" + widget, layout)
        style.configure("T" + widget, fieldbackground=CARD, foreground=TEXT,
                        insertcolor=TEXT, padding=(10, 6), arrowsize=14,
                        selectbackground="#28588d", selectforeground=TEXT)
        style.map("T" + widget, fieldbackground=[("readonly", CARD), ("disabled", "#202c40")],
                  foreground=[("disabled", MUTED), ("readonly", TEXT)],
                  background=[("readonly", CARD), ("active", "#354f73")],
                  arrowcolor=[("disabled", MUTED), ("!disabled", TEXT)])
    style.configure("Device.Treeview", background=CARD, fieldbackground=CARD,
                    foreground=TEXT, rowheight=32, borderwidth=0)
    style.map("Device.Treeview", background=[("selected", "#28588d")],
              foreground=[("selected", TEXT)])
    style.configure("Treeview.Heading", background="#24354f", foreground=TEXT,
                    font=("Segoe UI", 10, "bold"), padding=(8, 6), relief="flat")
    style.map("Treeview.Heading", background=[("active", "#354f73")])
    style.configure("TScrollbar", troughcolor=PANEL, background="#415572",
                    borderwidth=0, arrowsize=12, arrowcolor=TEXT)
    style.configure("TProgressbar", background=ACCENT, troughcolor=CARD,
                    borderwidth=0, thickness=6)
    return style
