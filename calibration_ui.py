"""Tk dialog for generating a stand-alone tool calibration KRL coupon."""
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox, ttk
from calibration_engine import CalibrationOptions, generate_calibration_krl
from scrollable_ui import ScrollableFrame
from help_center import open_help
from tooltips import add_tooltip, apply_tooltips

CALIBRATION_HELP = {
    "mode": "Choose speed samples, fill-spacing samples, or a grid that varies both.",
    "program_name": "KRL identifier for the generated calibration program.",
    "origin_x_mm": "Coupon origin X in the selected robot base, in millimeters.",
    "origin_y_mm": "Coupon origin Y in the selected robot base, in millimeters.",
    "speed_min_ms": "Lowest drawing speed to sample, in meters per second.",
    "speed_max_ms": "Highest drawing speed to sample, in meters per second.",
    "speed_count": "Number of evenly spaced drawing-speed samples.",
    "spacing_min_mm": "Smallest hatch spacing to sample, in millimeters.",
    "spacing_max_mm": "Largest hatch spacing to sample, in millimeters.",
    "spacing_count": "Number of evenly spaced hatch-spacing samples.",
    "sample_width_mm": "Width of each calibration sample, in millimeters.",
    "sample_height_mm": "Height of each calibration sample, in millimeters.",
    "sample_gap_mm": "Gap between neighboring calibration samples, in millimeters.",
}


def open_calibration_dialog(parent, profile):
    win=tk.Toplevel(parent); win.title("Tool calibration mode"); win.transient(parent); win.grab_set()
    win.geometry("660x600"); win.minsize(520,420)
    footer=ttk.Frame(win,padding=(12,4,12,12)); footer.pack(side="bottom",fill="x")
    scroller=ScrollableFrame(win,padding=12,horizontal=True); scroller.pack(fill="both",expand=True)
    body=scroller.content
    heading=ttk.Label(body,text="Generate a calibration coupon",font=("Segoe UI",12,"bold"))
    heading.grid(row=0,column=0,columnspan=3,sticky="w",pady=(0,10))
    add_tooltip(heading,"Compare labeled samples, then copy suitable values into the tool and fill settings.")
    specs=[("Mode","mode","choice",("Speed and fill grid","Speed only","Fill spacing only")),("Program name","program_name","str",None),("Origin X (mm)","origin_x_mm","float",None),("Origin Y (mm)","origin_y_mm","float",None),("Minimum speed (m/s)","speed_min_ms","float",None),("Maximum speed (m/s)","speed_max_ms","float",None),("Speed samples","speed_count","int",None),("Minimum fill spacing (mm)","spacing_min_mm","float",None),("Maximum fill spacing (mm)","spacing_max_mm","float",None),("Spacing samples","spacing_count","int",None),("Sample width (mm)","sample_width_mm","float",None),("Sample height (mm)","sample_height_mm","float",None),("Gap between samples (mm)","sample_gap_mm","float",None)]
    defaults=CalibrationOptions(); vars={}
    for row,(label,key,kind,choices) in enumerate(specs,2):
        caption=ttk.Label(body,text=label)
        caption.grid(row=row,column=0,sticky="w",pady=2)
        v=tk.StringVar(value=str(getattr(defaults,key))); vars[key]=(v,kind)
        if kind=="choice": w=ttk.Combobox(body,textvariable=v,values=choices,state="readonly",width=24)
        else:w=ttk.Entry(body,textvariable=v,width=27)
        w.grid(row=row,column=1,columnspan=2,sticky="ew",pady=2)
        add_tooltip(caption,CALIBRATION_HELP[key])
        add_tooltip(w,CALIBRATION_HELP[key])
    status=ttk.Label(footer,text="",foreground="#ff6b6b",wraplength=480,justify="left"); status.pack(fill="x",pady=(0,4))
    def generate():
        try:
            kw={}
            for key,(v,kind) in vars.items(): kw[key]=int(v.get()) if kind=="int" else float(v.get()) if kind=="float" else v.get()
            opts=CalibrationOptions(**kw); text=generate_calibration_krl(profile,opts)
            path=filedialog.asksaveasfilename(parent=win,title="Save calibration KRL",defaultextension=".src",initialfile=opts.program_name+".src",filetypes=(("KUKA source","*.src"),("All files","*.*")))
            if not path:return
            # The emitter already uses the controller's selected line endings.
            # Text-mode newline conversion would turn CRLF into CR-CR-LF.
            Path(path).write_bytes(text.encode(profile.controller.encoding))
            messagebox.showinfo("Calibration program created",f"Wrote {Path(path).name}\n\nEach sample is labeled in the KRL comments with its speed and fill spacing.",parent=win)
            win.destroy()
        except Exception as exc: status.configure(text=str(exc))
    buttons=ttk.Frame(footer); buttons.pack(anchor="e")
    ttk.Button(buttons,text="Cancel",command=win.destroy).pack(side="right")
    generate_button=ttk.Button(buttons,text="Generate calibration KRL",command=generate)
    generate_button.pack(side="right",padx=(0,6))
    body.columnconfigure(1,weight=1)
    win.wait_visibility(); win.focus_set()
    win.calibration_fields=vars
    win.calibration_status=status
    win.generate_button=generate_button
    win.scrollable_form=scroller
    win.bind("<F1>", lambda _e: open_help(win,"calibration"))
    apply_tooltips(win)
    return win

__all__=["open_calibration_dialog"]
