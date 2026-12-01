"""Launch the desktop application and surface startup errors in windowed mode."""
import os
from pathlib import Path
import traceback


def main():
    try:
        from Vector_2_Robot import main as run_app
        run_app()
    except Exception:
        details = traceback.format_exc()
        log_path = Path(os.environ.get("LOCALAPPDATA") or Path.home()) / "Vector2KRL" / "startup-error.log"
        try:
            log_path.parent.mkdir(parents=True, exist_ok=True)
            log_path.write_text(details, encoding="utf-8")
            message = f"Vector2KRL could not start. Error details were saved to:\n{log_path}"
        except OSError:
            message = "Vector2KRL could not start:\n\n" + details[-2500:]
        try:
            import tkinter as tk
            from tkinter import messagebox
            root = tk.Tk()
            root.withdraw()
            messagebox.showerror("Vector2KRL startup error", message, parent=root)
            root.destroy()
        except Exception:
            pass
        raise


if __name__ == "__main__":
    main()
