"""Tk window and theme settings shared by the app's entry points."""
import sys
from tkinter import font, ttk


def configure_window(root):
    root.columnconfigure(0, weight=1)
    root.resizable(True, True)
    if sys.platform != "linux":
        return

    families = {name.casefold(): name for name in font.families(root)}
    preferred = ("Ubuntu Sans", "Ubuntu", "Noto Sans", "DejaVu Sans", "Nimbus Sans L", "Helvetica")
    family = next((families[name.casefold()] for name in preferred if name.casefold() in families), None)
    if family:
        for name in ("TkDefaultFont", "TkTextFont", "TkHeadingFont"):
            font.nametofont(name, root=root).configure(family=family, size=10)
        font.nametofont("TkHeadingFont", root=root).configure(weight="bold")
        root.option_add("*TCombobox*Listbox.font", "TkTextFont")

    root.configure(background="#f6f5f4")
    style = ttk.Style(root)
    style.theme_use("clam")
    style.configure(".", background="#f6f5f4", foreground="#242424")
    style.configure("TButton", background="#ffffff", padding=("7p", "3p"))
    style.map("TButton", background=[("pressed", "#d8e6fa"), ("active", "#edf3fc")])
    style.configure("TEntry", fieldbackground="#ffffff", padding=("4p", "3p"))
    style.map("TEntry", fieldbackground=[("readonly", "#ffffff")])
    style.configure("TCombobox", padding=("4p", "3p"))


def fit_window(root):
    """Resize for the current role after Tk has measured its controls."""
    root.update_idletasks()
    root.minsize(root.winfo_reqwidth(), root.winfo_reqheight())
    root.geometry("")
