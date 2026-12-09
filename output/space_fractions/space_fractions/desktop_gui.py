"""Native Tkinter desktop GUI for Space Fractions (no web server or browser required)."""

from __future__ import annotations

import random
import sys
import tkinter as tk
from pathlib import Path
from tkinter import messagebox, ttk

from .auth import Admin, User
from .game import Game, InvalidTransitionError
from .persistence import DEFAULT_ADMIN_USER, SQLiteStore
from .questions import Question, default_curriculum

BG_DARK = "#080d1a"
BG_CARD = "#111a2e"
BG_INPUT = "#182442"
FG_PRIMARY = "#eef3ff"
FG_MUTED = "#9db0d4"
ACCENT_CYAN = "#38bdf8"
ACCENT_GOOD = "#22c55e"
ACCENT_WARN = "#f59e0b"
ACCENT_BAD = "#ef4444"


class SpaceFractionsDesktopApp:
    """Standalone desktop window implementing Intro, Menu, Play, Score, Help, and Admin views."""

    def __init__(self, root: tk.Tk, *, store: SQLiteStore | None = None) -> None:
        self.root = root
        self.store = store or SQLiteStore()
        self.active_game: Game | None = None
        self.active_admin = Admin(DEFAULT_ADMIN_USER, self.store)
        self.current_view = "intro"
        self._anim_job: str | None = None

        self.root.title("Space Fractions — 6th-Grade Desktop Mission")
        self.root.geometry("920x660")
        self.root.minsize(820, 580)
        self.root.configure(bg=BG_DARK)

        self.username_var = tk.StringVar(value="Cadet Nova")
        self.direct_answer_var = tk.StringVar(value="")
        self.feedback_var = tk.StringVar(value="")

        # Admin editor variables
        self.admin_user_var = tk.StringVar(value=DEFAULT_ADMIN_USER)
        self.admin_pass_var = tk.StringVar(value="")
        self.new_qid_var = tk.StringVar(value="Q-11")
        self.new_prompt_var = tk.StringVar(value="")
        self.new_answer_var = tk.StringVar(value="")
        self.new_options_var = tk.StringVar(value="")
        self.new_explain_var = tk.StringVar(value="")

        # Animated starfield header (Introductory movie / telemetry banner)
        self.banner = tk.Canvas(self.root, height=96, bg="#050811", highlightthickness=0)
        self.banner.pack(fill="x", side="top")
        rng = random.Random(42)
        self._stars: list[tuple[int, float, float, float]] = []
        for _ in range(48):
            x = float(rng.randint(0, 920))
            y = float(rng.randint(8, 88))
            r = float(rng.choice((1, 1, 2)))
            speed = float(rng.uniform(0.8, 2.6))
            oid = self.banner.create_oval(x, y, x + r * 2, y + r * 2, fill="#bae6fd", outline="")
            self._stars.append((oid, x, y, speed))
        self.banner_title = self.banner.create_text(
            24,
            34,
            anchor="w",
            text="SPACE FRACTIONS // ORBITAL NAVIGATION TRAINER",
            fill=ACCENT_CYAN,
            font=("Segoe UI", 15, "bold"),
        )
        self.banner_sub = self.banner.create_text(
            24,
            64,
            anchor="w",
            text="Standalone Desktop Application • 6th-Grade Fraction Mastery",
            fill=FG_MUTED,
            font=("Segoe UI", 10),
        )

        self.container = tk.Frame(self.root, bg=BG_DARK)
        self.container.pack(fill="both", expand=True, padx=22, pady=16)

        self.root.protocol("WM_DELETE_WINDOW", self.close)
        self._animate_starfield()
        self.show_intro()

    def _animate_starfield(self) -> None:
        width = max(int(self.banner.winfo_width()), 920)
        updated: list[tuple[int, float, float, float]] = []
        for oid, x, y, speed in self._stars:
            nx = x - speed
            if nx < 0:
                nx = float(width)
            self.banner.coords(oid, nx, y, nx + 3, y + 3)
            updated.append((oid, nx, y, speed))
        self._stars = updated
        self._anim_job = self.root.after(60, self._animate_starfield)

    def _clear_container(self) -> None:
        for child in self.container.winfo_children():
            child.destroy()

    def _make_btn(
        self,
        parent: tk.Misc,
        text: str,
        command: object,
        *,
        bg: str = BG_INPUT,
        fg: str = FG_PRIMARY,
        width: int = 18,
    ) -> tk.Button:
        return tk.Button(
            parent,
            text=text,
            command=command,  # type: ignore[arg-type]
            bg=bg,
            fg=fg,
            activebackground=ACCENT_CYAN,
            activeforeground="#04111f",
            relief="flat",
            bd=0,
            padx=14,
            pady=9,
            width=width,
            cursor="hand2",
            font=("Segoe UI", 10, "bold"),
        )

    # 1. Introductory Movie / Story Briefing Scene
    def show_intro(self) -> None:
        self.current_view = "intro"
        self._clear_container()

        card = tk.Frame(
            self.container,
            bg=BG_CARD,
            padx=32,
            pady=28,
            highlightbackground="#23355c",
            highlightthickness=1,
        )
        card.pack(fill="both", expand=True)

        tk.Label(
            card,
            text="INTRODUCTORY MISSION BRIEFING — YEAR 2186",
            bg=BG_CARD,
            fg=ACCENT_CYAN,
            font=("Segoe UI", 13, "bold"),
        ).pack(anchor="w", pady=(0, 14))

        story = (
            "Commander, asteroid storms have destabilized the Deep-Space Relay!\n\n"
            "Your starship's warp injectors, oxygen reserves, and shield capacitors all run on "
            "exact FRACTION RATIOS. Every correct calculation charges the warp drive (+10 pts), "
            "while miscalculations drain one of your 3 hull shields.\n\n"
            "• Choose from the 4 navigation options OR enter any equivalent fraction "
            "(e.g. 2/4 = 1/2).\n"
            "• Pause and resume your mission anytime — all progress persists locally in SQLite."
        )
        tk.Label(
            card,
            text=story,
            bg=BG_CARD,
            fg=FG_PRIMARY,
            justify="left",
            wraplength=780,
            font=("Segoe UI", 11),
        ).pack(anchor="w", pady=(0, 24))

        self._make_btn(
            card,
            "Enter Main Menu →",
            self.show_menu,
            bg=ACCENT_CYAN,
            fg="#04111f",
            width=22,
        ).pack(anchor="w")

    # 2. Main Menu (UseCaseDiagram: Play Game, View Score, View Help, Update Questions)
    def show_menu(self) -> None:
        self.current_view = "menu"
        self._clear_container()

        card = tk.Frame(
            self.container,
            bg=BG_CARD,
            padx=28,
            pady=24,
            highlightbackground="#23355c",
            highlightthickness=1,
        )
        card.pack(fill="both", expand=True)

        tk.Label(
            card,
            text="MAIN MISSION CONSOLE",
            bg=BG_CARD,
            fg=ACCENT_CYAN,
            font=("Segoe UI", 14, "bold"),
        ).pack(anchor="w", pady=(0, 14))

        name_row = tk.Frame(card, bg=BG_CARD)
        name_row.pack(fill="x", pady=(0, 18))
        tk.Label(
            name_row,
            text="Cadet Callsign:",
            bg=BG_CARD,
            fg=FG_MUTED,
            font=("Segoe UI", 10, "bold"),
        ).pack(side="left", padx=(0, 10))
        tk.Entry(
            name_row,
            textvariable=self.username_var,
            bg=BG_INPUT,
            fg=FG_PRIMARY,
            insertbackground=FG_PRIMARY,
            relief="flat",
            font=("Consolas", 11),
            width=28,
        ).pack(side="left", ipady=5, ipadx=6)

        grid = tk.Frame(card, bg=BG_CARD)
        grid.pack(anchor="w", pady=8)

        self._make_btn(
            grid, "▶  Play Game", self.start_new_game, bg=ACCENT_CYAN, fg="#04111f", width=24
        ).grid(row=0, column=0, padx=(0, 12), pady=8)
        self._make_btn(grid, "★  View Score", self.show_scores, width=24).grid(
            row=0, column=1, padx=12, pady=8
        )
        self._make_btn(grid, "?  View Help", self.show_help, width=24).grid(
            row=1, column=0, padx=(0, 12), pady=8
        )
        self._make_btn(grid, "⚙  Admin: Update Questions", self.show_admin, width=24).grid(
            row=1, column=1, padx=12, pady=8
        )

        self._make_btn(card, "Replay Intro Scene", self.show_intro, width=20).pack(
            anchor="w", pady=(18, 0)
        )

    # 3. Play Game View (StateDiagram: Playing <-> Paused -> GameOver)
    def start_new_game(self) -> None:
        callsign = self.username_var.get().strip() or "Cadet"
        user = User(username=callsign)
        self.active_game = Game(store=self.store, username=user.username)
        user.play_game(self.active_game)
        self.feedback_var.set("")
        self.direct_answer_var.set("")
        self.show_play_screen()

    def show_play_screen(self) -> None:
        if self.active_game is None:
            self.show_menu()
            return
        if self.active_game.state == "GameOver":
            self.show_ending_scene()
            return

        self.current_view = "play"
        self._clear_container()
        game = self.active_game
        q = game.current_question()
        if q is None:
            game.game_over()
            self.show_ending_scene()
            return

        # HUD strip
        hud = tk.Frame(self.container, bg=BG_CARD, padx=16, pady=10)
        hud.pack(fill="x", pady=(0, 12))
        shields = "♥ " * game.lives + "♡ " * max(0, 3 - game.lives)
        tk.Label(
            hud,
            text=(
                f"Cadet: {game.username}   |   Score: {game.score}   |   "
                f"Streak: {game.streak}   |   Shields: {shields.strip()}   |   "
                f"Question: {game.question_index + 1}/{len(game.questions)}"
            ),
            bg=BG_CARD,
            fg=FG_PRIMARY,
            font=("Consolas", 11, "bold"),
        ).pack(side="left")

        state_color = ACCENT_WARN if game.state == "Paused" else ACCENT_GOOD
        tk.Label(
            hud,
            text=f"STATE: {game.state.upper()}",
            bg=BG_CARD,
            fg=state_color,
            font=("Consolas", 11, "bold"),
        ).pack(side="right")

        # Main question card
        qcard = tk.Frame(
            self.container,
            bg=BG_CARD,
            padx=26,
            pady=22,
            highlightbackground="#23355c",
            highlightthickness=1,
        )
        qcard.pack(fill="both", expand=True)

        tk.Label(
            qcard,
            text=f"TOPIC: {q.topic.upper()}",
            bg=BG_CARD,
            fg=ACCENT_CYAN,
            font=("Segoe UI", 10, "bold"),
        ).pack(anchor="w")

        is_paused = game.state == "Paused"
        prompt_disp = (
            "[ MISSION PAUSED — CLICK RESUME TO CONTINUE ]" if is_paused else q.get_prompt()
        )
        tk.Label(
            qcard,
            text=prompt_disp,
            bg=BG_CARD,
            fg=ACCENT_WARN if is_paused else FG_PRIMARY,
            wraplength=800,
            justify="left",
            font=("Segoe UI", 15, "bold"),
        ).pack(anchor="w", pady=(10, 18))

        # Multiple-choice option buttons (ClassDiagram Question.getOptions)
        opts_frame = tk.Frame(qcard, bg=BG_CARD)
        opts_frame.pack(anchor="w", pady=(0, 14))
        for idx, opt in enumerate(q.get_options()):
            btn = self._make_btn(
                opts_frame,
                f"Option {idx + 1}:   {opt}",
                lambda choice=opt: self.handle_answer(choice),
                width=24,
            )
            if is_paused:
                btn.configure(state="disabled")
            btn.grid(row=idx // 2, column=idx % 2, padx=(0, 12), pady=6)

        # Direct fraction input row
        entry_row = tk.Frame(qcard, bg=BG_CARD)
        entry_row.pack(fill="x", pady=(6, 10))
        tk.Label(
            entry_row,
            text="Or type any equivalent fraction (e.g. 3/4 or 6/8):",
            bg=BG_CARD,
            fg=FG_MUTED,
            font=("Segoe UI", 10),
        ).pack(side="left", padx=(0, 10))
        ans_entry = tk.Entry(
            entry_row,
            textvariable=self.direct_answer_var,
            bg=BG_INPUT,
            fg=FG_PRIMARY,
            insertbackground=FG_PRIMARY,
            relief="flat",
            font=("Consolas", 12),
            width=16,
            state="disabled" if is_paused else "normal",
        )
        ans_entry.pack(side="left", ipady=5, ipadx=6, padx=(0, 10))
        ans_entry.bind("<Return>", lambda _e: self.handle_answer(self.direct_answer_var.get()))

        sub_btn = self._make_btn(
            entry_row,
            "Submit Fraction",
            lambda: self.handle_answer(self.direct_answer_var.get()),
            bg=ACCENT_CYAN,
            fg="#04111f",
            width=16,
        )
        if is_paused:
            sub_btn.configure(state="disabled")
        sub_btn.pack(side="left")

        # Feedback banner
        tk.Label(
            qcard,
            textvariable=self.feedback_var,
            bg=BG_CARD,
            fg=ACCENT_CYAN,
            wraplength=800,
            justify="left",
            font=("Segoe UI", 10, "bold"),
        ).pack(anchor="w", pady=(8, 12))

        # Lifecycle controls (Pause / Resume / End Mission)
        ctrl_row = tk.Frame(qcard, bg=BG_CARD)
        ctrl_row.pack(fill="x", side="bottom")
        if is_paused:
            self._make_btn(
                ctrl_row,
                "▶ Resume Mission",
                self.toggle_pause,
                bg=ACCENT_GOOD,
                fg="#04111f",
                width=18,
            ).pack(side="left", padx=(0, 10))
        else:
            self._make_btn(ctrl_row, "⏸ Pause Mission", self.toggle_pause, width=18).pack(
                side="left", padx=(0, 10)
            )

        self._make_btn(
            ctrl_row, "⏹ End Mission", self.end_current_game, bg="#3b121d", fg="#fecaca", width=16
        ).pack(side="left")
        self._make_btn(ctrl_row, "Main Menu", self.show_menu, width=14).pack(side="right")

    def handle_answer(self, raw_answer: str) -> None:
        if self.active_game is None:
            return
        try:
            res = self.active_game.submit_answer(raw_answer)
        except (ValueError, InvalidTransitionError) as exc:
            self.feedback_var.set(f"⚠ {exc}")
            return

        self.direct_answer_var.set("")
        if res["correct"]:
            self.feedback_var.set(f"✔ Correct (+{res['points_awarded']} pts)! {res['explanation']}")
        else:
            self.feedback_var.set(f"✖ Incorrect (expected {res['expected']}). {res['explanation']}")

        if self.active_game.state == "GameOver":
            self.show_ending_scene()
        else:
            self.show_play_screen()

    def toggle_pause(self) -> None:
        if self.active_game is None:
            return
        if self.active_game.state == "Playing":
            self.active_game.pause()
        elif self.active_game.state == "Paused":
            self.active_game.resume()
        self.show_play_screen()

    def end_current_game(self) -> None:
        if self.active_game is None:
            return
        self.active_game.game_over()
        self.show_ending_scene()

    # 4. Ending Scene & Feedback (GameOver)
    def show_ending_scene(self) -> None:
        self.current_view = "ending"
        self._clear_container()
        game = self.active_game
        if game is None:
            self.show_menu()
            return

        acc = game.accuracy_percent()
        rank = (
            "FLEET ADMIRAL (Mastery)"
            if acc >= 85 and game.lives > 0
            else "STAR NAVIGATOR (Proficient)"
            if acc >= 60
            else "CADET IN TRAINING (Review Fraction Guides)"
        )

        card = tk.Frame(
            self.container,
            bg=BG_CARD,
            padx=26,
            pady=22,
            highlightbackground="#23355c",
            highlightthickness=1,
        )
        card.pack(fill="both", expand=True)

        tk.Label(
            card,
            text="MISSION DEBRIEFING & FEEDBACK",
            bg=BG_CARD,
            fg=ACCENT_CYAN,
            font=("Segoe UI", 14, "bold"),
        ).pack(anchor="w")
        tk.Label(
            card,
            text=(
                f"Cadet: {game.username}   •   Final Score: {game.view_score()} pts   •   "
                f"Accuracy: {acc}% ({len(game.history)} answered)   •   Rank: {rank}"
            ),
            bg=BG_CARD,
            fg=ACCENT_GOOD if acc >= 60 else ACCENT_WARN,
            font=("Segoe UI", 11, "bold"),
        ).pack(anchor="w", pady=(6, 14))

        log_box = tk.Text(
            card,
            height=13,
            bg=BG_INPUT,
            fg=FG_PRIMARY,
            relief="flat",
            font=("Consolas", 10),
            wrap="word",
        )
        log_box.pack(fill="both", expand=True, pady=(0, 14))
        if not game.history:
            log_box.insert("end", "Mission ended before any questions were answered.\n")
        for idx, item in enumerate(game.history, start=1):
            mark = "PASS" if item["correct"] else "MISS"
            log_box.insert(
                "end",
                f"[{idx:02d}] {mark} | {item['prompt']}\n"
                f"     Submitted: {item['submitted']} | Expected: {item['expected']} | "
                f"{item['explanation']}\n\n",
            )
        log_box.configure(state="disabled")

        btns = tk.Frame(card, bg=BG_CARD)
        btns.pack(fill="x")
        self._make_btn(
            btns, "▶ Play Again", self.start_new_game, bg=ACCENT_CYAN, fg="#04111f", width=18
        ).pack(side="left", padx=(0, 10))
        self._make_btn(btns, "★ View Scoreboard", self.show_scores, width=18).pack(
            side="left", padx=(0, 10)
        )
        self._make_btn(btns, "Main Menu", self.show_menu, width=16).pack(side="right")

    # 5. View Score Leaderboard (SQLite durable scores)
    def show_scores(self) -> None:
        self.current_view = "scores"
        self._clear_container()

        card = tk.Frame(
            self.container,
            bg=BG_CARD,
            padx=26,
            pady=22,
            highlightbackground="#23355c",
            highlightthickness=1,
        )
        card.pack(fill="both", expand=True)

        tk.Label(
            card,
            text="GALACTIC SCOREBOARD (PERSISTED IN SQLITE)",
            bg=BG_CARD,
            fg=ACCENT_CYAN,
            font=("Segoe UI", 13, "bold"),
        ).pack(anchor="w", pady=(0, 12))

        cols = ("cadet", "score", "streak", "state", "updated")
        tree = ttk.Treeview(card, columns=cols, show="headings", height=12)
        for col, heading, w in (
            ("cadet", "Cadet", 160),
            ("score", "Score", 90),
            ("streak", "Streak", 90),
            ("state", "Status", 110),
            ("updated", "Recorded (UTC)", 240),
        ):
            tree.heading(col, text=heading)
            tree.column(col, width=w, anchor="w")
        for row in self.store.list_top_scores(15):
            tree.insert(
                "",
                "end",
                values=(
                    row["username"],
                    row["score"],
                    row["streak"],
                    row["state"],
                    row["updated_at"],
                ),
            )
        tree.pack(fill="both", expand=True, pady=(0, 14))
        self._make_btn(card, "← Back to Main Menu", self.show_menu, width=20).pack(anchor="w")

    # 6. View Help (6th-grade fraction tutorial)
    def show_help(self) -> None:
        self.current_view = "help"
        self._clear_container()

        card = tk.Frame(
            self.container,
            bg=BG_CARD,
            padx=26,
            pady=22,
            highlightbackground="#23355c",
            highlightthickness=1,
        )
        card.pack(fill="both", expand=True)

        tk.Label(
            card,
            text="6TH-GRADE FRACTION NAVIGATION HANDBOOK",
            bg=BG_CARD,
            fg=ACCENT_CYAN,
            font=("Segoe UI", 13, "bold"),
        ).pack(anchor="w", pady=(0, 12))

        guide = (
            "1. Adding & Subtracting Fractions:\n"
            "   Find a common denominator first. Example: 1/2 + 1/3 = 3/6 + 2/6 = 5/6.\n\n"
            "2. Multiplying Fractions:\n"
            "   Multiply numerators and denominators: (3/4) * (2/3) = 6/12 = 1/2.\n\n"
            "3. Dividing by a Fraction:\n"
            "   Keep the first fraction, flip the second (reciprocal), and multiply:\n"
            "   (3/4) / (1/8) = (3/4) * (8/1) = 24/4 = 6.\n\n"
            "4. Simplifying & Equivalent Fractions:\n"
            "   Divide top and bottom by their Greatest Common Divisor (18/24 -> 3/4).\n"
            "   Space Fractions accepts any mathematically equivalent fraction!"
        )
        tk.Label(
            card,
            text=guide,
            bg=BG_CARD,
            fg=FG_PRIMARY,
            justify="left",
            wraplength=790,
            font=("Consolas", 10),
        ).pack(anchor="w", pady=(0, 18))
        self._make_btn(card, "← Back to Main Menu", self.show_menu, width=20).pack(anchor="w")

    # 7. Admin Question Editor (ASR-2 PBKDF2-HMAC-SHA256 authenticated)
    def show_admin(self) -> None:
        self.current_view = "admin"
        self._clear_container()

        card = tk.Frame(
            self.container,
            bg=BG_CARD,
            padx=26,
            pady=20,
            highlightbackground="#23355c",
            highlightthickness=1,
        )
        card.pack(fill="both", expand=True)

        tk.Label(
            card,
            text="ADMIN QUESTION BANK CONSOLE (ASR-2 PROTECTED)",
            bg=BG_CARD,
            fg=ACCENT_CYAN,
            font=("Segoe UI", 13, "bold"),
        ).pack(anchor="w", pady=(0, 10))

        if not self.active_admin.is_authenticated:
            tk.Label(
                card,
                text=(
                    "Enter Admin credentials to modify curriculum questions "
                    "(default local demo user: admin / password: admin-space-2026):"
                ),
                bg=BG_CARD,
                fg=FG_MUTED,
                font=("Segoe UI", 10),
            ).pack(anchor="w", pady=(0, 12))

            form = tk.Frame(card, bg=BG_CARD)
            form.pack(anchor="w", pady=6)
            tk.Label(form, text="Username:", bg=BG_CARD, fg=FG_PRIMARY).grid(
                row=0, column=0, sticky="w", pady=4
            )
            tk.Entry(
                form, textvariable=self.admin_user_var, bg=BG_INPUT, fg=FG_PRIMARY, width=24
            ).grid(row=0, column=1, padx=8, pady=4)
            tk.Label(form, text="Password:", bg=BG_CARD, fg=FG_PRIMARY).grid(
                row=1, column=0, sticky="w", pady=4
            )
            tk.Entry(
                form,
                textvariable=self.admin_pass_var,
                show="*",
                bg=BG_INPUT,
                fg=FG_PRIMARY,
                width=24,
            ).grid(row=1, column=1, padx=8, pady=4)

            btn_row = tk.Frame(card, bg=BG_CARD)
            btn_row.pack(anchor="w", pady=14)
            self._make_btn(
                btn_row,
                "Unlock Admin Console",
                self._handle_admin_login,
                bg=ACCENT_CYAN,
                fg="#04111f",
                width=22,
            ).pack(side="left", padx=(0, 10))
            self._make_btn(btn_row, "← Back to Menu", self.show_menu, width=16).pack(side="left")
            return

        questions = self.store.load_questions()
        tk.Label(
            card,
            text=(
                f"Authenticated as '{self.active_admin.username}' • "
                f"{len(questions)} questions in SQLite"
            ),
            bg=BG_CARD,
            fg=ACCENT_GOOD,
            font=("Segoe UI", 10, "bold"),
        ).pack(anchor="w", pady=(0, 8))

        q_list = tk.Listbox(card, height=7, bg=BG_INPUT, fg=FG_PRIMARY, font=("Consolas", 10))
        q_list.pack(fill="x", pady=(0, 10))
        for q in questions:
            q_list.insert("end", f"{q.id}: {q.prompt}  [Ans: {q.answer}]")

        add_box = tk.Frame(card, bg=BG_CARD)
        add_box.pack(fill="x", pady=4)
        for row_i, (lbl, var, w) in enumerate(
            (
                ("Question ID:", self.new_qid_var, 16),
                ("Prompt:", self.new_prompt_var, 56),
                ("Correct Answer (e.g. 5/8):", self.new_answer_var, 20),
                ("Options (comma-separated, >=2):", self.new_options_var, 56),
                ("Explanation:", self.new_explain_var, 56),
            )
        ):
            tk.Label(add_box, text=lbl, bg=BG_CARD, fg=FG_MUTED).grid(
                row=row_i, column=0, sticky="w", pady=2
            )
            tk.Entry(add_box, textvariable=var, bg=BG_INPUT, fg=FG_PRIMARY, width=w).grid(
                row=row_i, column=1, sticky="w", padx=8, pady=2
            )

        act_row = tk.Frame(card, bg=BG_CARD)
        act_row.pack(fill="x", pady=(10, 0))
        self._make_btn(
            act_row,
            "Save / Upsert Question",
            self._handle_admin_upsert,
            bg=ACCENT_CYAN,
            fg="#04111f",
            width=22,
        ).pack(side="left", padx=(0, 10))
        self._make_btn(
            act_row, "Reset Default Curriculum", self._handle_admin_reset, width=22
        ).pack(side="left", padx=(0, 10))
        self._make_btn(act_row, "Logout & Menu", self._handle_admin_logout, width=16).pack(
            side="right"
        )

    def _handle_admin_login(self) -> None:
        self.active_admin = Admin(
            self.admin_user_var.get().strip() or DEFAULT_ADMIN_USER, self.store
        )
        ok = self.active_admin.authenticate(self.admin_pass_var.get())
        self.admin_pass_var.set("")
        if not ok:
            messagebox.showerror(
                "Access Denied", "Invalid admin username or password.", parent=self.root
            )
            return
        self.show_admin()

    def _handle_admin_upsert(self) -> None:
        try:
            opts = [o.strip() for o in self.new_options_var.get().split(",") if o.strip()]
            new_q = Question(
                id=self.new_qid_var.get().strip(),
                prompt=self.new_prompt_var.get().strip(),
                answer=self.new_answer_var.get().strip(),
                options=opts,
                explanation=self.new_explain_var.get().strip(),
            )
            existing = [q for q in self.store.load_questions() if q.id != new_q.id]
            existing.append(new_q)
            self.active_admin.update_questions(existing)
            self.new_prompt_var.set("")
            self.new_answer_var.set("")
            self.new_options_var.set("")
            self.new_explain_var.set("")
            self.show_admin()
        except (ValueError, PermissionError) as exc:
            messagebox.showerror("Invalid Question", str(exc), parent=self.root)

    def _handle_admin_reset(self) -> None:
        self.active_admin.update_questions(default_curriculum())
        self.show_admin()

    def _handle_admin_logout(self) -> None:
        self.active_admin.logout()
        self.show_menu()

    def close(self) -> None:
        if self._anim_job is not None:
            try:
                self.root.after_cancel(self._anim_job)
            except Exception:
                pass
            self._anim_job = None
        self.root.destroy()


def launch_desktop(db_path: Path | str | None = None) -> int:
    """Enable Windows DPI awareness and launch the standalone Space Fractions desktop window."""
    if sys.platform == "win32":
        try:
            import ctypes

            ctypes.windll.shcore.SetProcessDpiAwareness(1)
        except Exception:
            pass

    root = tk.Tk()
    store = SQLiteStore(db_path) if db_path is not None else SQLiteStore()
    SpaceFractionsDesktopApp(root, store=store)
    root.mainloop()
    return 0
