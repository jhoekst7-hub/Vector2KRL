"""Review OCR and font geometry before replacing traced image contours."""

import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox, ttk
from scrollable_ui import ScrollableFrame
from tooltips import add_tooltip, apply_tooltips


class TextRegionWindow(ttk.Frame):
    """OCR controls docked over the artwork settings, beside the normal canvas."""

    def __init__(self, app):
        super().__init__(app.artwork_sidebar,padding=6)
        self.app=app
        self.place(x=0,y=0,relwidth=1,relheight=1)
        self.lift()
        header=ttk.Frame(self)
        header.pack(fill="x")
        ttk.Label(header,text="OCR / Replace text",style="Head.TLabel").pack(side="left")
        ttk.Button(header,text="Close",command=self.close).pack(side="right")
        ttk.Button(header,text="Zoom to selection",command=lambda:self.panel.run(self.panel.zoom_selection)).pack(side="right",padx=4)
        footer=ttk.Frame(self)
        footer.pack(side="bottom",fill="x")
        self.feedback=ttk.Label(footer,wraplength=380,justify="left")
        self.feedback.pack(fill="x",pady=5)
        self.controls_scroll=ScrollableFrame(self)
        self.controls_scroll.pack(fill="both",expand=True)
        self.panel=TextRegionPanel(self.controls_scroll.content,app)
        self.panel.pack(fill="x")
        self._tab_views={}
        self._current_tab=self.panel.pages.select()
        self.panel.pages.bind("<<NotebookTabChanged>>",self._on_tab_changed)
        self.panel.status.pack_forget()
        self.panel.status_changed=self._set_feedback
        self.panel.approve_button.destroy()
        actions=ttk.Frame(footer)
        actions.pack(fill="x")
        self.panel.next_button=ttk.Button(actions,text="Find font & preview",command=lambda:self.panel.run(self.panel.compare_clicked))
        self.panel.next_button.pack(side="left")
        self.panel.next_button.state(["disabled"])
        self.panel.approve_button=ttk.Button(actions,text="Approve replacement",style="Accent.TButton",command=lambda:self.panel.run(self.panel.approve))
        self.panel.approve_button.pack(side="left",padx=4)
        self.panel.approve_button.state(["disabled"])
        self.undo_last_button=ttk.Button(footer,text="Undo last",command=lambda:self.panel.run(self.panel.undo_last))
        self.undo_last_button.pack(side="left",pady=4)
        self.undo_all_button=ttk.Button(footer,text="Undo all",command=self._undo_all)
        self.undo_all_button.pack(side="left",padx=4)
        self._sync_undo_buttons()
        apply_tooltips(self)

    def _on_tab_changed(self, event):
        if event.widget is not self.panel.pages:
            return
        selected = self.panel.pages.select()
        if selected == self._current_tab:
            return
        if self._current_tab:
            self._tab_views[self._current_tab] = self.controls_scroll.view_position()
        self._current_tab = selected
        self.controls_scroll.restore_view(self._tab_views.get(selected, (0, 0)))

    def _set_feedback(self, text):
        self.feedback.configure(text=text)
        self._sync_undo_buttons()

    def _sync_undo_buttons(self):
        state = ["!disabled"] if self.app.text_overrides else ["disabled"]
        self.undo_last_button.state(state)
        self.undo_all_button.state(state)

    def _undo_all(self):
        count = len(self.app.text_overrides)
        if count > 1 and not messagebox.askyesno(
                "Undo all replacements",
                f"Remove all {count} approved text replacements?", parent=self):
            return
        self.panel.run(self.panel.undo)

    def close(self):
        self.app._close_ocr_tool()
        self.app.redraw_step1()
        self.app.focus_set()

class TextRegionPanel(ttk.Frame):
    def __init__(self, parent, app):
        super().__init__(parent)
        self.app = app
        self.detected = []
        self.candidates = []
        self.search_cancel = None
        self.batch_lines=[]
        self.ring_line = None
        self.bind("<Destroy>",lambda _: self.cancel_search())
        self.preview_loops = []
        self.fitted_preview_loops = []
        self.removed_count = 0
        self.region = tk.StringVar()
        self.text = tk.StringVar()
        self.color = tk.StringVar(value="#ffffff")
        self.limit = tk.IntVar(value=160)
        self.auto_font = tk.BooleanVar(value=False)
        self.shared_font=tk.BooleanVar(value=True)
        self.editing_line=None

        self.pages = ttk.Notebook(self)
        self.pages.pack(fill="both",expand=True)
        self.read_page = ttk.Frame(self.pages,padding=6)
        self.style_page = ttk.Frame(self.pages,padding=6)
        self.pages.add(self.read_page,text="Read text")
        self.pages.add(self.style_page,text="Font & lettering")
        select = ttk.LabelFrame(self.read_page, text="Text region", padding=6)
        select.pack(fill="x", pady=(0, 6))
        ttk.Label(select, text="Pixel region: x, y, width, height").pack(anchor="w")
        region_entry=ttk.Entry(select, textvariable=self.region)
        region_entry.pack(fill="x")
        add_tooltip(region_entry,"Enter x, y, width, height in pixels, or Shift-drag a custom region on the artwork.")
        row = ttk.Frame(select); row.pack(fill="x", pady=3)
        ttk.Button(row, text="Detect text", command=lambda: self.run(self.detect_all)).pack(side="left")
        ttk.Button(row, text="Whole artwork", command=lambda: self.run(self.whole_image)).pack(side="left", padx=4)
        lines_area = ttk.Frame(select)
        lines_area.pack(fill="x")
        ttk.Button(row,text="Select all lines",command=self.select_all_lines).pack(side="left")
        self.lines = tk.Listbox(lines_area, height=6, selectmode="extended", exportselection=False)
        lines_scroll = ttk.Scrollbar(lines_area, orient="vertical", command=self.lines.yview)
        self.lines.configure(yscrollcommand=lines_scroll.set)
        lines_scroll.pack(side="right", fill="y")
        self.lines.pack(side="left", fill="x", expand=True)
        add_tooltip(self.lines,"Select detected lines. Ctrl-click or Shift-click to select multiple lines for a shared font.")
        self.lines.bind("<<ListboxSelect>>", lambda _event: self.run(self.pick_line))
        ttk.Checkbutton(select,text="Use one font for selected lines",variable=self.shared_font,
                        command=self.clear_preview).pack(anchor="w",pady=3)

        wording = ttk.LabelFrame(self.read_page, text="Wording", padding=6)
        wording.pack(fill="x", pady=(0, 6))
        self.bend = tk.StringVar(value="0")
        arc = ttk.Frame(wording)
        arc.pack(fill="x",pady=(0,4))
        ttk.Label(arc,text="Arc sweep (degrees)").pack(side="left")
        bend_entry=ttk.Entry(arc,textvariable=self.bend,width=7)
        bend_entry.pack(side="left",padx=4)
        add_tooltip(bend_entry,"Set the text arc sweep in degrees; use 0 for straight text.")
        ttk.Button(wording, text="Read selected region", command=lambda: self.run(self.ocr)).pack(anchor="w")
        self.word_entry = ttk.Entry(wording, textvariable=self.text)
        self.word_entry.pack(fill="x")
        add_tooltip(self.word_entry,"Review and correct the recognized wording before comparing fonts.")
        ttk.Checkbutton(wording, text="Compare fonts after OCR", variable=self.auto_font).pack(anchor="w", pady=(3, 0))

        self.continue_button = ttk.Button(self.read_page,text="Continue to lettering",
                                          command=lambda: self.pages.select(self.style_page))
        self.continue_button.pack(anchor="e",pady=4)
        self.continue_button.state(["disabled"])
        fonts = ttk.LabelFrame(self.style_page, text="Font match", padding=6)
        fonts.pack(fill="x", pady=(0, 6))
        row = ttk.Frame(fonts); row.pack(fill="x")
        self.compare_button = ttk.Button(row, text="Compare local fonts", command=lambda: self.run(self.compare_clicked))
        self.compare_button.pack(side="left")
        ttk.Button(row, text="Choose font file", command=lambda: self.run(self.choose_font)).pack(side="left", padx=4)
        row = ttk.Frame(fonts); row.pack(fill="x", pady=3)
        ttk.Label(row, text="Search first").pack(side="left")
        limit_entry=ttk.Entry(row, textvariable=self.limit, width=6)
        limit_entry.pack(side="left", padx=4)
        add_tooltip(limit_entry,"Maximum number of local fonts to compare.")
        ttk.Label(row, text="local fonts").pack(side="left")
        self.screen_fonts=tk.BooleanVar(value=True)
        ttk.Checkbutton(fonts,text="Screen fonts by first distinctive letter",
                        variable=self.screen_fonts).pack(anchor="w")
        fonts_area = ttk.Frame(fonts)
        fonts_area.pack(fill="x")
        self.list = tk.Listbox(fonts_area, height=5, exportselection=False)
        fonts_scroll = ttk.Scrollbar(fonts_area, orient="vertical", command=self.list.yview)
        self.list.configure(yscrollcommand=fonts_scroll.set)
        fonts_scroll.pack(side="right", fill="y")
        self.list.pack(side="left", fill="x", expand=True)
        add_tooltip(self.list,"Select a ranked font candidate to preview it on the artwork.")
        self.list.bind("<<ListboxSelect>>", lambda _event: self.run(self.use_recommendation))
        self.fit_letters=tk.BooleanVar(value=True)
        ttk.Checkbutton(fonts,text="Fit each letter to its source position",variable=self.fit_letters,
                        command=self.clear_preview).pack(anchor="w",pady=3)
        effects = ttk.LabelFrame(fonts, text="Lettering adjustments", padding=4)
        effects.pack(fill="x")
        self.effects = {}
        for index, (key, label) in enumerate((("bold","Bold"),("italic","Italic"),
                                               ("underline","Underline"),("strike","Strikethrough"))):
            flag = tk.BooleanVar()
            self.effects[key] = flag
            ttk.Checkbutton(effects, text=label, variable=flag,
                            command=self.clear_preview).grid(row=index//2,column=index%2,sticky="w")
        self.spacing = tk.StringVar(value="0")
        for row_index, (label, var) in enumerate((("Arc sweep (degrees)",self.bend),
                                                  ("Tracking (1/160 em)",self.spacing)),2):
            caption=ttk.Label(effects,text=label)
            caption.grid(row=row_index,column=0,sticky="w")
            entry=ttk.Entry(effects,textvariable=var,width=7)
            entry.grid(row=row_index,column=1,sticky="w")
            explanation=("Set the text arc sweep in degrees; use 0 for straight text." if var is self.bend else
                         "Adjust spacing between letters in units of 1/160 em.")
            add_tooltip(caption,explanation); add_tooltip(entry,explanation)
            var.trace_add("write", self._input_changed)
        ttk.Button(effects,text="Preview lettering",command=lambda: self.run(self.preview)).grid(row=4,column=0,sticky="w")
        ttk.Button(effects,text="Use suggestion",command=lambda: self.run(self.use_recommendation)).grid(row=4,column=1,sticky="w")
        ttk.Button(fonts, text="Clear preview", command=self.clear_preview).pack(anchor="w", pady=(3, 0))

        approval = ttk.LabelFrame(self.style_page, text="Replacement layer", padding=6)
        approval.pack(fill="x", pady=(0, 6))
        ttk.Label(approval, text="Replacement layer color (#rrggbb)").pack(anchor="w")
        ttk.Entry(approval, textvariable=self.color, width=12).pack(anchor="w")
        row = ttk.Frame(approval); row.pack(fill="x")
        self.approve_button = ttk.Button(row, text="Replace selected vectors", command=lambda: self.run(self.approve))
        self.approve_button.pack(side="left")
        self.approve_button.state(["disabled"])
        ttk.Checkbutton(approval, text="Keep approved OCR when reimporting or retracing",
                        variable=self.app.keep_approved_ocr).pack(anchor="w", pady=(4, 0))
        ttk.Button(approval, text="Export approved choices JSON...", command=lambda: self.run(self.save_choices)).pack(anchor="w", pady=(4, 0))
        self.status = ttk.Label(self, text="Select a text line or region to begin.", wraplength=355, justify="left")
        self.status.pack(anchor="w")
        self.region.trace_add("write", self._region_changed)
        self.text.trace_add("write", self._source_changed)
        self.bend.trace_add("write",lambda *_: self.cancel_search())

    def _region_changed(self,*_):
        self.editing_line=None
        self.ring_line=None
        self.batch_lines=[]
        self._source_changed()

    def _source_changed(self, *_):
        if self.editing_line is not None:
            self.editing_line["text"]=self.text.get()
        self.cancel_search()
        self.candidates.clear()
        self.list.delete(0,"end")
        self.continue_button.state(["!disabled" if self.text.get().strip() else "disabled"])
        if hasattr(self,"next_button"):
            self.next_button.state(["!disabled" if self.text.get().strip() else "disabled"])
        self.clear_preview()

    def run(self, action):
        try: action()
        except Exception as exc: self.set_status(f"{type(exc).__name__}: {exc}")

    def set_status(self, text):
        self.status.configure(text=text)
        callback = getattr(self, "status_changed", None)
        if callback: callback(text)

    def _input_changed(self, *_):
        self.clear_preview()

    def refresh_preview(self):
        self.app.redraw_step1()
        callback = getattr(self, "preview_changed", None)
        if callback: callback()

    def clear_preview(self):
        self.approve_button.configure(text="Approve replacement")
        self.proposals=[]
        self.direct_preview=None
        self.preview_loops = []
        self.fitted_preview_loops = []
        self.removed_count = 0
        self.approve_button.state(["disabled"])
        self.refresh_preview()

    def source_image(self):
        return self.app._text_source_data()[0]

    def bounds(self):
        if self.source_image() is None: raise ValueError("Import artwork first")
        try:
            values = [int(value.strip()) for value in self.region.get().split(",")]
            if len(values) != 4: raise ValueError
            x, y, w, h = values
        except ValueError as exc:
            if not self.region.get().strip():
                self.whole_image()
                return self.bounds()
            raise ValueError("Enter a region as x,y,width,height") from exc
        iw, ih = self.source_image().size
        if w <= 0 or h <= 0 or x < 0 or y < 0 or x + w > iw or y + h > ih:
            raise ValueError("Region must be inside the source image")
        return x, y, x + w, y + h

    def whole_image(self):
        if self.source_image() is None: raise ValueError("Import artwork first")
        self.lines.selection_clear(0,"end")
        w, h = self.source_image().size
        self.region.set(f"0,0,{w},{h}")
        self.set_status("Whole artwork selected. Detect lines or enter the wording manually.")

    def zoom_selection(self):
        import vector_io
        l,t,r,b=self.bounds()
        regions=[(l,t,r-l,b-t)]+[row["region"] for row in self.batch_lines]
        transform=self.app._text_source_data()[1]
        corners=[vector_io.pixel_to_world(transform,u,v) for x,y,w,h in regions
                 for u in (x,x+w) for v in (y,y+h)]
        self.app.fit_view(bounds=vector_io.bounds_of([corners]))

    def detect_all(self):
        from font_rebuild import detect_lines
        if self.source_image() is None: raise ValueError("Import artwork first")
        self.cancel_search()
        self.batch_lines=[]
        self.editing_line=None
        self.clear_preview()
        self.set_status("Reading text lines...")
        self.update_idletasks()
        self.detected = self.app._artwork_task("Detecting text","Reading straight lines and curved seal lettering…",
                                              detect_lines,self.source_image())
        self.lines.delete(0, "end")
        for line in self.detected:
            kind="Curved" if "ring" in line else "Banner" if "baseline" in line else "Line"
            self.lines.insert("end", f"{kind}   {line['text']}   ({line['confidence']:.0f}/100)")
        if not self.detected:
            self.set_status("No text detected. Drag a text region in the preview and type the wording.")
            return
        self.lines.selection_set(0)
        self.pick_line()

    def select_all_lines(self):
        self.lines.selection_set(0,"end")
        self.pick_line()

    def pick_line(self):
        if not self.lines.curselection():
            self.cancel_search()
            self.batch_lines=[]
            self.editing_line=None
            self.clear_preview()
            return
        indices=self.lines.curselection()
        line = self.detected[indices[0]]
        self.region.set(",".join(map(str, line["region"])))
        self.batch_lines=[self.detected[i] for i in indices[1:]]
        self.ring_line=line if "glyph_boxes" in line else None
        if "color" in line:self.color.set(line["color"])
        self.text.set(line["text"])
        self.editing_line=line
        self.set_status(f"Review {line['text']!r}, then click Find font & preview.")
        if self.batch_lines:
            self.set_status(f"{len(indices)} lines selected. Review the wording, then find fonts or choose a font file.")
        if self.auto_font.get(): self._auto_match()

    def ocr(self):
        from font_rebuild import recognize
        if not self.region.get(): self.whole_image()
        bounds = self.bounds()
        if self.ring_line:
            self.text.set(self.ring_line["text"])
            self.set_status("Review the detected wording, then click Find font & preview.")
            return
        bend = self.arc_angle()
        if bounds == (0, 0, *self.source_image().size) and not bend:
            self.detect_all(); return
        recognized = recognize(self.source_image().crop(bounds),bend=bend)
        if not recognized:
            self.set_status("No text recognized in this region. Type the wording manually.")
            return
        self.text.set(recognized)
        self.set_status("Review the recognized wording before approval.")
        if self.auto_font.get(): self._auto_match()

    def arc_angle(self):
        value=float(self.bend.get() or 0)
        if not -180 <= value <= 180:raise ValueError("Enter an arc sweep between -180 and 180 degrees")
        return value

    def _auto_match(self):
        # Successful OCR must remain visible even if optional font comparison
        # cannot run or the user has not imported the staged artwork yet.
        try:
            self.match(background=True)
        except Exception as exc:
            self.set_status(f"Text read successfully. Font comparison: {exc}")

    def choose_font(self):
        path = filedialog.askopenfilename(title="Choose local font", filetypes=[("Font files", "*.ttf *.otf")])
        if path: self.match(paths=[Path(path)],background=True)

    def cancel_search(self):
        if self.search_cancel is not None:
            self.search_cancel.set()
            self.search_cancel = None
            if self.compare_button.winfo_exists():
                self.compare_button.configure(text="Compare local fonts")
            if hasattr(self,"next_button") and self.next_button.winfo_exists():
                self.next_button.configure(text="Find font & preview")

    def compare_clicked(self):
        if self.search_cancel is None:
            if self.app.processing_pending and self.app.selected_source_path:
                selected=self.region.get()
                ring=self.ring_line
                self.app.run_selected_import()
                if self.app.processing_pending:
                    self.set_status("Import could not finish. Check the artwork settings and retry.")
                    return
                self.region.set(selected)
                self.ring_line=ring
            self.match(background=True)
        else:
            self.cancel_search()
            self.set_status("Font search canceled.")

    def match(self, paths=None, *, background=False):
        from font_rebuild import match_fonts
        text = self.text.get().strip()
        if not text: raise ValueError("Enter or recognize text first")
        region = self.bounds()
        limit = max(1, min(2000, self.limit.get()))
        screen_fonts=self.screen_fonts.get()
        crop = self.source_image().crop(region)
        bend = self.arc_angle()
        if self.ring_line:
            from ring_text import lettering_strip
            from font_rebuild import _ocr_image
            line=self.ring_line
            crop=line["strip"] if "baseline" in line else lettering_strip(_ocr_image(self.source_image()),line)
            bend=0
        letter_metrics={}
        if self.app.result and not self.app.processing_pending and (self.ring_line or not bend):
            from text_geometry import source_letter_frames
            from outline_score import isolated_letter_metrics
            frames=source_letter_frames(text,self.app.raw_contours,self.app.result.pixel_transform,region,self.ring_line)
            letter_metrics=isolated_letter_metrics(frames)
        self.cancel_search()
        self.clear_preview()
        self.list.delete(0,"end")
        self.candidates.clear()
        self.pages.select(self.style_page)
        self.set_status("Comparing local fonts...")
        if not background:
            self._show_matches(match_fonts(crop,text,limit,paths=paths,bend=bend,letter_metrics=letter_metrics,
                                           screen_fonts=screen_fonts),region,text)
            return
        from queue import Queue, Empty
        from threading import Event, Thread
        cancel = self.search_cancel = Event()
        results = Queue()
        self.compare_button.configure(text="Cancel search")
        if hasattr(self,"next_button"):self.next_button.configure(text="Cancel font search")
        def search():
            try:results.put(match_fonts(crop,text,limit,paths=paths,bend=bend,cancel=cancel,letter_metrics=letter_metrics,
                                        screen_fonts=screen_fonts))
            except Exception as exc:results.put(exc)
        def collect():
            if cancel.is_set():return
            try:result = results.get_nowait()
            except Empty:
                self.after(80,collect)
                return
            self.cancel_search()
            if isinstance(result,Exception):
                self.set_status(str(result))
            elif self.ring_line or self.arc_angle()==bend:
                self.run(lambda: self._show_matches(result,region,text))
            else:
                self.set_status("Arc changed. Compare fonts again.")
        Thread(target=search,daemon=True).start()
        self.after(80,collect)

    def _show_matches(self,candidates,region,text):
        if not candidates: raise ValueError("No usable font matches found")
        if (len(candidates)>1 and self.fit_letters.get() and self.app.result and
                not self.app.processing_pending and (self.ring_line or not self.arc_angle())):
            from text_geometry import rank_positioned_fonts
            candidates=self.app._artwork_task("Ranking fonts","Comparing exterior outlines after letter placement.",
                                              rank_positioned_fonts,candidates,text,self.app.raw_contours,
                                              self.app.result.pixel_transform,region,self.ring_line)
        self.matched_region = region
        self.matched_text = text
        self.candidates = candidates
        self.list.delete(0, "end")
        for candidate in candidates:
            styles=[name for name in ("bold","italic","underline")
                    if candidate[name] or candidate.get("native_"+name)]
            score=candidate.get("shape_score",candidate.get("placement_score",candidate["score"]))
            stage="shape" if "shape_score" in candidate else "placed" if "placement_score" in candidate else "search"
            self.list.insert("end", f"{score:.0%} {stage}   {candidate['face_name']}   "
                             f"{', '.join(styles) or 'regular'}   {candidate['tracking']:+d}")
        self.list.selection_set(0)
        self.pages.select(self.style_page)
        self.use_recommendation()

    def use_recommendation(self):
        if not self.list.curselection():return
        candidate=self.candidates[self.list.curselection()[0]]
        for name in ("bold","italic","underline"):
            self.effects[name].set(candidate[name])
        self.spacing.set(str(candidate["tracking"]))
        self.preview()

    def preview(self):
        if self.app.result is None or self.app.processing_pending or not self.app._text_source_data()[1]:
            self.set_status("Import the artwork first to preview replacement geometry.")
            return
        if not self.list.curselection(): return
        if self.bounds() != self.matched_region or self.text.get().strip() != self.matched_text:
            raise ValueError("Region or wording changed; compare fonts again")
        candidate = self.candidates[self.list.curselection()[0]]
        self.clear_preview()
        self.set_status("Fitting replacement font outlines for preview...")
        self.update_idletasks()
        from motion_cost import MotionCostProfile
        jobs=[(self.matched_text,self.matched_region,self.ring_line,candidate,self.color.get())]
        for row in self.batch_lines:
            x,y,w,h=row["region"]
            region=(x,y,x+w,y+h)
            line=row if "glyph_boxes" in row else None
            crop=self.source_image().crop(region)
            if line:
                from ring_text import lettering_strip
                from font_rebuild import _ocr_image
                crop=line["strip"] if "baseline" in line else lettering_strip(_ocr_image(self.source_image()),line)
            from font_rebuild import foreground_mask
            import numpy as np
            ys,xs=np.where(foreground_mask(crop)>.5)
            if not len(xs):raise ValueError(f"No visible lettering for {row['text']}")
            box=(int(xs.min()),int(ys.min()),int(xs.max()+1),int(ys.max()+1))
            face=dict(candidate,box=box)
            if not self.shared_font.get():
                from font_rebuild import match_fonts
                from text_geometry import source_letter_frames
                from outline_score import isolated_letter_metrics
                frames=source_letter_frames(row["text"],self.app.raw_contours,self.app.result.pixel_transform,region,line)
                metrics=isolated_letter_metrics(frames)
                limit=max(1,min(2000,self.limit.get()))
                screen=self.screen_fonts.get()
                def search_line():
                    return match_fonts(crop,row["text"],limit,letter_metrics=metrics,screen_fonts=screen)[0]
                face=self.app._artwork_task("Finding font",row["text"],search_line)
            jobs.append((row["text"],region,line,face,row.get("color",self.color.get())))
        all_fitted=[]
        proposals=[]
        overlays=[]
        removed_count=0
        scores=[]
        for index,(text,region,line,face,color) in enumerate(jobs):
            own_style=index>0 and not self.shared_font.get()
            proposal,fitted,overlay,removed,score,placement=self._preview_line(text,region,line,face,color,own_style)
            proposals.append(proposal)
            all_fitted.extend(fitted)
            overlays.extend(overlay)
            removed_count+=removed
            scores.append(score)
        self.proposals=proposals
        self.preview_loops=[loop for proposal in proposals for loop in proposal["loops"]]
        self.fitted_preview_loops=overlays
        self.removed_count=removed_count
        self.direct_preview=(self.app.result,self.app.raw_contours,MotionCostProfile.from_controller(self.app.machine.controller),all_fitted)
        final_score=scores[0]
        if len(jobs)>1:
            self.approve_button.configure(text=f"Approve {len(jobs)} lines")
            self.approve_button.state(["!disabled"])
            self.refresh_preview()
            self.set_status(f"Review {len(jobs)} lines on the artwork. " +
                            (f"Shared font: {candidate['face_name']}. " if self.shared_font.get() else "Fonts matched individually. ") +
                            f"Outline scores range from {min(scores):.0%} to {max(scores):.0%}.")
            return
        self.approve_button.state(["!disabled"])
        self.refresh_preview()
        error = max((c.measured_error_mm for c in all_fitted), default=0)
        search_stage=(f"Isolated letter shapes {candidate['shape_score']:.1%}." if "shape_score" in candidate
                      else f"Whole-line font search {candidate['score']:.1%}.")
        if candidate.get("full_fonts",0)<candidate.get("screened_fonts",0):
            search_stage+=f" Full comparison on {candidate['full_fonts']} of {candidate['screened_fonts']} fonts."
        self.set_status(f"{placement} {search_stage} Final outer-outline match {final_score:.1%}. Click Approve replacement to replace "
                        f"{self.removed_count} original contours. Sampled fit error {error:.4f} mm.")

    def _preview_line(self,text,region,line,candidate,color,own_style=False):
        x, y, _, _ = region
        a, b, c, d = candidate["box"]
        box = (x + a, y + b, x + c, y + d)
        if line:box=(a,b,c,d)
        from vector_io import pixel_scale
        scale = pixel_scale(self.app.result.pixel_transform)
        # Font curves are in pixels here. Flatten them below the 0.01 mm
        # approved-text error budget before applying the image registration.
        tolerance_px = min(0.15, 0.005 / max(scale, 1e-12))
        effects={key: flag.get() for key,flag in self.effects.items()}
        spacing=float(self.spacing.get() or 0)
        if own_style:
            effects.update({k:candidate[k] for k in ("bold","italic","underline")})
            spacing=candidate["tracking"]
        groups=[]
        placement="Whole-line layout."
        if self.fit_letters.get():
            if spacing!=candidate["tracking"] or (self.arc_angle() and not line):
                placement="Using whole-line layout for your lettering adjustments."
            else:
                from text_geometry import fit_source_letters,straight_banner_slope
                groups=fit_source_letters(text,candidate["font"],self.app.raw_contours,
                                          self.app.result.pixel_transform,region,line,
                                          tolerance_px,effects["bold"],effects["italic"])
                placement=(f"Fitted {len(groups)} letters individually." if groups else
                           "Using whole-line layout because individual letters could not all be paired.")
                if groups and straight_banner_slope(line) is not None:
                    placement+=" Position adjusted along the baseline only."
        if not groups:
            from text_geometry import layout_source_letters
            groups=layout_source_letters(text,candidate["font"],spacing,box,line,
                                         0 if line else self.arc_angle(),tolerance_px,
                                         effects["bold"],effects["italic"])
        loops=[loop for group in groups for loop in group]
        if effects["underline"] or effects["strike"]:
            from text_geometry import decorate_letters
            loops=decorate_letters(groups,effects["underline"],effects["strike"])
        from text_geometry import apply_overrides
        from workflow_options import direct_vector_geometry
        from motion_cost import MotionCostProfile
        from reconstruction import primitive_points
        import vector_io
        from color_trace import ColoredContour
        transform = self.app.result.pixel_transform
        contours = [ColoredContour([vector_io.pixel_to_world(transform, *p) for p in loop],
                                   color, "font replacement") for loop in loops]
        profile=MotionCostProfile.from_controller(self.app.machine.controller)
        fitted, _report = self.app._artwork_task("Preparing replacement",
                                                 "Fitting the lettering outlines for approval…",
                                                 direct_vector_geometry,contours,profile)
        fitted_loops = [[vector_io.world_to_pixel(transform, *p)
                                      for p in primitive_points(c.primitives, .00125)] for c in fitted]
        proposal = dict(region=region, loops=loops, color=color)
        if line:proposal["glyph_boxes"]=line["glyph_boxes"]
        replaced=apply_overrides(self.app.raw_contours,transform,[proposal])
        removed=len(self.app.raw_contours)+len(loops)-len(replaced)
        from outline_score import registered_outline_score
        remaining={id(c) for c in replaced}
        original=[[vector_io.world_to_pixel(transform,*pt) for pt in c] for c in self.app.raw_contours
                  if id(c) not in remaining]
        letter_height=d-b
        if line:
            heights=sorted(y1-y0 for _,y0,_,y1 in line["glyph_boxes"])
            letter_height=heights[len(heights)//2]
        final_score=registered_outline_score(original,fitted_loops,letter_height)
        return proposal,fitted,fitted_loops,removed,final_score,placement

    def approve(self):
        if not self.preview_loops: raise ValueError("Compare a font and inspect its preview first")
        if self.bounds() != self.matched_region or self.text.get().strip() != self.matched_text:
            raise ValueError("Region or wording changed; compare fonts again")
        color = self.color.get().strip().lower()
        if len(color) != 7 or not color.startswith("#"): raise ValueError("Use a #rrggbb layer color")
        int(color[1:], 16)
        from text_geometry import commit_direct_text
        if not self.direct_preview:raise ValueError("Preview the lettering again before approval.")
        proposals=[dict(p) for p in self.proposals]
        proposals[0]["color"]=color
        commit_direct_text(self.app,proposals,self.direct_preview)
        self.clear_preview()
        count = len(self.app.text_overrides)
        self.set_status(f"Replaced selected vectors. {count} approved text region{'s' if count != 1 else ''}; direct-fit geometry is ready. Review the main artwork before generating a new toolpath.")

    def undo_last(self):
        self._undo_replacements(all_replacements=False)

    def undo(self):
        self._undo_replacements(all_replacements=True)

    def _undo_replacements(self, *, all_replacements):
        if not self.app.text_overrides:
            self.set_status("No approved text replacements to undo.")
            return
        previous = list(self.app.text_overrides)
        from text_geometry import undo_direct_text
        if undo_direct_text(self.app,len(previous) if all_replacements else 1):
            self.clear_preview()
            self.set_status(f"Replacement undone. {len(self.app.text_overrides)} approved regions remain.")
            return
        if all_replacements:
            self.app.text_overrides.clear()
        else:
            self.app.text_overrides.pop()
        self.clear_preview()
        try:
            if not self.app._reimport():
                raise ValueError("Artwork could not be rebuilt")
        except Exception as exc:
            self.app.text_overrides[:] = previous
            try:
                restored = self.app._reimport()
            except Exception:
                restored = False
            detail = ("Previous replacements were restored." if restored else
                      "Previous replacements are retained, but the artwork could not be rebuilt.")
            raise ValueError(f"Could not undo the replacement. {detail}") from exc
        remaining = len(self.app.text_overrides)
        self.set_status(f"Text replacement{'s' if all_replacements else ''} undone. "
                        f"{remaining} approved region{'s' if remaining != 1 else ''} "
                        f"{'remain' if remaining != 1 else 'remains'}.")

    def save_choices(self):
        import json
        if not self.app.text_overrides: raise ValueError("Approve a text replacement before saving")
        path = filedialog.asksaveasfilename(title="Save approved text geometry", defaultextension=".json", filetypes=[("JSON", "*.json")])
        if path:
            Path(path).write_text(json.dumps(dict(source=self.app._text_source, overrides=self.app.text_overrides), indent=2), encoding="utf-8")
            self.set_status(f"Saved {len(self.app.text_overrides)} approved text choices.")


