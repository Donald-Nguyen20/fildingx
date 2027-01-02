# ui/help_dialog.py
from __future__ import annotations

from PySide6.QtWidgets import QListWidget, QTextEdit
from PySide6.QtCore import Qt

from ui import kit, themes
from ui.claude_assistant.modes import MODES


class HelpDialog(kit.Window):
    """The guide (F1): a list of pages at the left, the page picked at the right."""

    def __init__(self, parent=None):
        super().__init__("User Guide", parent)
        self.resize(980, 680)

        # ===== LEFT: TOC =====
        self.toc = QListWidget()
        self.toc.setFixedWidth(320)
        self.toc.setFocusPolicy(Qt.NoFocus)

        # ===== RIGHT: CONTENT =====
        self.viewer = QTextEdit()
        self.viewer.setReadOnly(True)
        self.viewer.setFocusPolicy(Qt.NoFocus)

        self.col.addLayout(kit.line(self.toc, (self.viewer, 1), gap=kit.GAP))

        # ===== CONTENT =====
        self.pages = {
            "Overview": self.page_overview(),
            "Quick start": self.page_quick_start(),
            "File Search": self.page_file_search(),
            "What can be typed": self.page_advanced_query(),
            "Preview & Notes": self.page_notes(),
            "DB Search": self.page_index_search(),
            "NotebookLM": self.page_notebooklm(),
            "Data Brain": self.page_data_brain(),
            "Data Brain: install and sign in": self.page_data_brain_setup(),
            "Containers": self.page_containers(),
            "Tools and Add-ons": self.page_tools(),
            "Create DB": self.page_create_db(),
            "Duplicates": self.page_duplicates(),
            "Batch Rename": self.page_batch_rename(),
            "Keys and mouse": self.page_shortcuts(),
            "Workflow templates": self.page_workflow_templates(),
            "Troubleshooting": self.page_troubleshooting(),
        }

        self.toc.addItems(self.pages.keys())
        self.toc.currentTextChanged.connect(self.on_select)
        self.toc.setCurrentRow(0)

    # ================= EVENTS =================
    def on_select(self, key: str):
        self.viewer.setHtml(self.pages.get(key, "<h3>No content</h3>"))

    # ================= HTML HELPERS =================
    @staticmethod
    def _base_style() -> str:
        # What Qt's rich text knows of CSS, in the colours in use.
        c = themes.now()
        return f"""
        <style>
            body {{ font-size: 13px; line-height: 1.45; }}
            h2 {{ margin: 12px 0 6px 0; color: {c.accent}; }}
            h3 {{ margin: 10px 0 6px 0; }}
            .hint {{ background: {c.soft}; margin: 8px 0; }}
            .warn {{ background: {c.red_bg}; margin: 8px 0; }}
            .ok {{ background: {c.green_bg}; margin: 8px 0; }}
            code, .kbd, pre {{ background: {c.line2}; font-family: Consolas; }}
            pre {{ margin: 4px 0 8px 0; }}
            table {{ border-collapse: collapse; width: 100%; margin: 8px 0; border-color: {c.line}; }}
            th, td {{ border: 1px solid {c.line}; padding: 6px 8px; vertical-align: top; }}
            th {{ background: {c.page}; }}
            ul {{ margin: 6px 0 10px 18px; }}
            ol {{ margin: 6px 0 10px 18px; }}
        </style>
        """

    # ================= PAGES =================
    def page_overview(self) -> str:
        return f"""
        {self._base_style()}
        <body>
        <h2>File Search &amp; Management</h2>
        <p>The app finds plant documents, keeps those of one job together, and answers questions from them.
        The bar at the left has the four tabs at the top and the panels that open beside them at the
        bottom. The button above the tabs changes the colours of the app.</p>

        <table>
          <tr><th>Where</th><th>What it does</th><th>Use it when</th></tr>
          <tr><td><b>File Search</b></td>
              <td>Finds files by name in any folder, shows their pages and keeps your notes on them</td>
              <td>You remember part of a name or a document number, or files are to be copied, moved or deleted</td></tr>
          <tr><td><b>DB Search</b></td>
              <td>Finds words, KKS tags and switchboards inside the documents of a database, and equipment by its
              name; shows what the plant's lists and the DCS logic say about it</td>
              <td>You look for what a document says, or for the values of a motor, a valve or a measurement</td></tr>
          <tr><td><b>NotebookLM</b></td>
              <td>Asks your notebooks at Google, with the passages an answer rests on; makes mind maps, reports,
              slides, quizzes and more of them</td>
              <td>You study a set of documents</td></tr>
          <tr><td><b>Data Brain</b></td>
              <td>Claude answers from the document database and the DCS logic, diagnoses faults, writes reports,
              fills in forms, and runs what you suppose on the logic, in time</td>
              <td>The answer has to be put together from several documents, or from the logic</td></tr>
          <tr><td><b>Containers</b></td><td>Keeps the files of one job together, without moving them</td>
              <td>The same documents are needed again and again</td></tr>
          <tr><td><b>Tools</b></td><td>Duplicates, folder lists, folder sync, notes in Excel, Google Sheet, Create DB,
              LOTO drawings</td>
              <td>A folder is to be tidied, or a database is to be made</td></tr>
          <tr><td><b>Add-ons</b></td><td>Opens your own programs</td><td>You use a CAD viewer, a PDF tool… beside the app</td></tr>
          <tr><td><b>Config LLM</b></td><td>The keys and models for translation and Vision AI</td><td>Once, on a new computer</td></tr>
        </table>

        <div class="ok"><span class="kbd">F1</span> opens this guide anywhere in the app.</div>
        </body>
        """

    def page_quick_start(self) -> str:
        return f"""
        {self._base_style()}
        <body>
        <h2>Quick start</h2>

        <h3>1) Find a file by its name</h3>
        <ol>
          <li><b>File Search</b>: choose the folder with the button that has a folder on it.</li>
          <li>Type part of the name and press Enter.</li>
          <li>Click a file to read it beside the list; double-click to open it in its own program.</li>
        </ol>

        <h3>2) Find what a document says</h3>
        <ol>
          <li><b>DB Search</b>: type words, a KKS tag (<code>10LCB10AP010</code>), a piece of equipment
              (<code>condensate pump A</code>) or a switchboard (<code>MCC-STG-1B</code>) and press Enter.</li>
          <li>Click a document: its page opens with the words framed in red.</li>
        </ol>

        <h3>3) Ask a question</h3>
        <ol>
          <li><b>Data Brain</b>: type the question and press Enter. Signing in to Claude is done once, with <b>Login</b>.</li>
        </ol>

        <h3>4) Keep the files of a job together</h3>
        <ol>
          <li><b>Containers</b>, at the bottom of the bar, then <b>New</b>: give it a name
              (<code>UAT Trip 2026-01</code>).</li>
          <li>Pick a file in File Search, then <b>Add file</b> in the panel.</li>
        </ol>

        <h3>5) Keep notes on a PDF</h3>
        <ol>
          <li>Click the PDF in File Search and change from <b>Page</b> to <b>Notes</b> beside the list.</li>
          <li>Write, and add pictures. The notes are saved when you pick another file, or with <b>Save notes</b>.</li>
        </ol>
        </body>
        """

    def page_advanced_query(self) -> str:
        return f"""
        {self._base_style()}
        <body>
        <h2>What can be typed</h2>
        <p>In the box of <b>File Search</b>. Small and capital letters are the same.</p>
        <table>
          <tr><th>You type</th><th>It finds</th></tr>
          <tr><td><code>trip</code></td><td>Names that hold these letters</td></tr>
          <tr><td><code>pump, fan</code></td><td>Names with either word</td></tr>
          <tr><td><code>UAT*trip</code></td><td>Names with both, in any order. Three or more have to stand in the order typed</td></tr>
          <tr><td><code>report % backup</code></td><td>Names with the first and without the second: leaves out backups and
              old copies. <code>UAT*trip % old</code> works too</td></tr>
          <tr><td><code>@deareator</code></td><td>Names nearly like it, for a word you are not sure how to spell</td></tr>
          <tr><td><code>folder:boiler</code></td><td>Folders in place of files; the comma and <code>*</code> work here too. A
              double-click opens a folder, a right-click can add it to those searched</td></tr>
        </table>
        <div class="hint">Too many files: add a second word with <code>*</code>, or shut out with <code>%</code> what is in
        the way. None: type less of the name, then try <code>@</code>.</div>

        <h3>Commands</h3>
        <p>These need no folder.</p>
        <table>
          <tr><th>You type</th><th>It does</th></tr>
          <tr><td><code>$synonym</code></td><td>Opens the list of synonyms that <code>@</code> uses</td></tr>
          <tr><td><code>$stats</code></td><td>Shows the files opened most often, by year and by month, with the days of the
              last 16 weeks on which each was opened</td></tr>
          <tr><td><code>@colour0</code> to <code>@colour{len(themes.PALETTES) - 1}</code></td>
              <td>The colours of the app: {", ".join(p.name for p in themes.PALETTES)}. The button at the top of the bar at
              the left does the same</td></tr>
        </table>
        </body>
        """

    def page_file_search(self) -> str:
        return f"""
        {self._base_style()}
        <body>
        <h2>File Search</h2>

        <h3>Searching</h3>
        <ul>
          <li>Choose the folder, type part of the name, press Enter. The folders inside it are searched too.</li>
          <li>The folder is chosen with the button that has a folder on it. The box before it only shows where is
              searched, and nothing is typed in it; a long path keeps its last folders. Point at it for the whole.</li>
          <li>Click the word <b>Folder</b> to search in several folders at once, and again for one.</li>
          <li>Words that work well: a document number, a KKS code (<code>LCB</code>, <code>10LCB10</code>), a kind of
              drawing (<code>P&amp;ID</code>, <code>SLD</code>, <code>wiring</code>), a machine (<code>feed pump</code>).
              What else can be typed is on the next page.</li>
        </ul>

        <h3>The list</h3>
        <ul>
          <li>Each file has its name, its folder, its date and its size. The picture says what it is for: P&amp;ID,
              piping, logic, instruments, manual and so on, told from the name and the folder alone, with no
              file opened.</li>
          <li>The coloured chips above count the kinds. A click on one shows only those files; <b>All</b> shows
              all again.</li>
          <li><b>Function</b>, at the right, is the order of the list: by function, name, date, size, type or
              folder. Pick the same again to turn it round.</li>
          <li>The button with the lines puts each file on one line, to see more of them. <b>Preview</b> shows or
              hides the pages beside the list.</li>
        </ul>

        <h3>What can be done with a file</h3>
        <ul>
          <li><b>Click</b>: read it beside the list (PDF). <b>Double-click</b>: open it.</li>
          <li><b>Click its picture</b>, or press Space: tick it. <b>Ctrl+A</b> ticks all that are shown,
              <b>Ctrl+Shift+A</b> none.</li>
          <li><b>Right-click</b>: open its folder, copy its path or name, add it to NotebookLM, ask about it, copy,
              move or delete it. This is done with the files that are ticked, or with the ones picked when none is.</li>
        </ul>
        </body>
        """

    def page_data_brain(self) -> str:
        return f"""
        {self._base_style()}
        <body>
        <h2>Data Brain</h2>
        <p>Claude answers from the documents of a database made with <b>Tools, Create DB</b>, and from the DCS logic.
        It says where each statement comes from: a click on a citation opens the page, with its words framed.</p>

        <h3>Before the first question</h3>
        <ul>
          <li><b>Login</b>, top right, signs in to Claude: once on each computer, see <b>Data Brain: install and sign in</b>.</li>
          <li>Top left stand the <b>database of documents</b> and the <b>folder of DCS logic</b> it answers from. Click
              one to choose it, to choose another or to leave it out. Both are remembered.</li>
          <li>Beside the account: the <b>model</b> that answers and how long it thinks, and the gear, which holds
              instructions sent with every question, for example "Answer briefly, in Vietnamese". The gear is
              coloured while there are some.</li>
        </ul>

        <h3>Asking</h3>
        <ul>
          <li>Pick how to ask over the input line, type, press Enter. The next question may follow up on the last
              answer; <b>New question</b> starts afresh.</li>
          <li>The paper clip attaches files. They can be dropped on the chat too, and a picture pasted with
              <b>Ctrl+V</b>. What is attached stands over the input line, where × takes it off.</li>
          <li>While an answer is made the dot pulses and the input line says for how long; <b>Stop</b> ends it.</li>
          <li>A question that names a device, a signal or a level is looked up in the logic at once: the result stands
              on a card above the answer, and a click on a name there opens the sheet of the DCS design that makes
              it. Logic in an answer is shown as that sheet too, cut to the part that makes the signal: click it to
              open the whole sheet and follow its rows.</li>
          <li>The sign at the top right of an answer copies it.</li>
        </ul>

        <h3>The ways of asking</h3>
        <table>
          <tr><th>Button</th><th>What it is for</th></tr>
          {"".join(f"<tr><td><b>{mode.label}</b></td><td>{mode.what}</td></tr>" for mode in MODES)}
        </table>
        <div class="warn">All but <b>Ask</b> and <b>Web Ask</b> need a database of documents, and to run what you
        suppose takes the DCS logic. The app says so when it is missing.</div>

        <h3>Old questions</h3>
        <p>The list at the left holds the last 20 conversations asked on this computer, each under its first question:
        a conversation is the questions asked one after the other, from one <b>New question</b> to the next. Click one to
        see all of it as it was answered; a question typed then goes on with it and is kept in it. When a 21st is begun,
        the oldest goes. Type in the box above the list to find words in any question or answer: a click on what is
        found shows the conversation at that question. A right-click deletes a conversation, <b>Delete all…</b> all of
        them.</p>

        <h3>Diagnose</h3>
        <ol>
          <li>Describe the symptom, for example <code>IDF bearing vibration high</code>.</li>
          <li>The causes stand at the right, the likeliest first. A click on one shows why, with its evidence; a click
              on the evidence opens the page.</li>
          <li><b>Write the KV-OP report</b> makes a Word file of it: Introduction, Abnormal Status, Analysis, Suggestion,
              Execution Plan, Conclusion.</li>
          <li>The clock over the causes brings back earlier diagnoses.</li>
        </ol>

        <h3>Work Pack and Quick Card</h3>
        <p>Both make a Word file and open it. A <b>Work Pack</b> gathers what a job needs: safety, procedures with their
        document numbers, drawings, alarm and trip set points, tools, spare parts, the sequence and the references.
        A <b>Quick Card</b> is one page on a machine.</p>
        <div class="ok">Reports and files are kept in <code>app_data/reports</code>, beside the program.</div>

        <h3>Create File</h3>
        <p>Say what the file should contain and pick one of your forms (Word, Excel or PDF), the best match first. It is
        filled in from the documents. <b>Add form…</b> copies a form into your library; a right-click on one edits its
        keywords, shows it in its folder or removes it.</p>

        <h3>Trend Data</h3>
        <ol>
          <li><b>Import CSV…</b>: one or more exports of the Long Term Data viewer, or any table with a time column. A
              table can be pasted too.</li>
          <li>The chart draws every sample, one lane for a signal, with the <b>alarm</b> (amber) and <b>trip</b> (red)
              levels of its KKS tag from the set point lists and the DCS. The table below lists what was passed, what
              came first being 1. A level far from the data is named at the lane's edge (▲ Trip HH 110). Point at a
              signal's name to see which list each level comes from.</li>
          <li>Ctrl + wheel zooms, a drag moves, a double-click shows the whole span. A column whose name holds no KKS
              tag has <b>Set KKS tag…</b>; a right-click changes the tag of any other.</li>
          <li>To have the fault diagnosed, type a short symptom and press <b>Analyze</b>: Claude gets the data and the
              order in which the levels were passed, and answers as in Diagnose. <b>Open the chart</b> in the chat
              shows the chart again.</li>
        </ol>
        <p>Passing a level is not proof that the alarm or trip acted: delays and permissives are not in the data.</p>

        <h3>What if, in time</h3>
        <p>In <b>Ask</b>, suppose something and say how it changes. It may be about any system:</p>
        <ul>
          <li><i>From 660 to 264 MW net with mills A, B, D, E: the difference between Hold on and off?</i></li>
          <li><i>PAF A trips at 660 MW, what follows?</i> or <i>can we run all three feed pumps at 600 MW?</i></li>
          <li><i>The level of LP heater 4 rises 50 mm in 10 s, what does its control valve do? And with IR 350?</i></li>
          <li><i>As the unit stood at 07:30 on 12 October 2023, what if mill A had tripped?</i> Its history has to be
              loaded first (<b>Tools, Load Data</b>)</li>
        </ul>
        <p>The case is run on the whole DCS logic, its PIDs, timers and sequences included, and drawn under the
        answer; two ways compared are drawn over each other. <b>Open run</b> gives the chart, the events with their
        sheets, and <b>Open sheet</b>, which shows the sheet in <b>Simulate</b> as it stands at the time picked on
        the chart.</p>
        <p>With a load given, the load, the mills and the feed pumps do what the logic asks of them, in times that are
        partly assumed: the answer names them. Everything else is the logic alone: the plant does not answer to what
        a valve does, other motors and valves do at once what they are told, and a contact nobody states counts as
        0. The line over each chart says what was supposed.</p>
        </body>
        """

    def page_data_brain_setup(self) -> str:
        return f"""
        {self._base_style()}
        <body>
        <h2>Data Brain: install and sign in</h2>
        <p>Data Brain answers through <b>Claude Code</b>. The app does not ship the Claude Code CLI,
        so every machine installs it once and signs in once. Nothing else is needed — no Python,
        no Node.js.</p>

        <h3>What the machine needs</h3>
        <ul>
          <li>A Claude account on a paid plan: <b>Pro</b> or <b>Max</b> (Team / Enterprise also work).
              A Free account cannot use Claude Code.</li>
          <li>Internet access to <code>claude.ai</code> and <code>api.anthropic.com</code>. A company
              proxy or firewall that blocks them stops both the sign-in and the questions.</li>
        </ul>

        <h3>Step 1 — Install the Claude Code CLI (once per machine)</h3>
        <p>Open <b>PowerShell</b> (no admin rights needed) and run:</p>
        <pre>irm https://claude.ai/install.ps1 | iex</pre>
        <p>If only Command Prompt (CMD) is available, run these three lines one after another:</p>
        <pre>curl -fsSL https://claude.ai/install.cmd -o install.cmd
install.cmd
del install.cmd</pre>
        <p>To check, open a <b>new</b> PowerShell window and run <code>claude --version</code>.
        The CLI is installed to <code>%USERPROFILE%\\.local\\bin\\claude.exe</code>. The app looks there
        directly, so it does not need to be restarted after the install.</p>
        <div class="warn">
          Use the installer above, <b>not</b> <code>npm install</code>.
        </div>

        <h3>Step 2 — Sign in (once per Windows user)</h3>
        <ol>
          <li>Open the <b>Data Brain</b> tab and click <b>Login</b>.</li>
          <li>A console window opens and runs <code>claude auth login</code>, then the browser opens the
              Claude sign-in page. Sign in and approve the access request.</li>
          <li>If the browser does not open, copy the link the console prints into a browser. If the page
              shows a code, paste it back into the console.</li>
          <li>Back in the app, the badge at the top right turns to your <b>email · plan</b> within about two
              minutes. Data Brain is ready.</li>
        </ol>
        <div class="ok">
          The sign-in is kept by Claude Code, not by the app: it survives restarts and does not have
          to be repeated.
        </div>

        <h3>The words beside Login (top right of the Data Brain tab)</h3>
        <table>
          <tr><th>It says</th><th>Meaning</th><th>What to do</th></tr>
          <tr><td><b>email · plan</b></td><td>Signed in</td><td>Nothing — ask away</td></tr>
          <tr><td><b>not signed in</b></td><td>CLI installed, nobody signed in</td>
              <td>Click <b>Login</b></td></tr>
          <tr><td><b>Claude CLI not found</b></td><td>CLI not installed on this machine</td>
              <td>Step 1, then <b>Login</b>. No restart is needed</td></tr>
          <tr><td><b>sign-in unknown</b></td><td>The app could not read <code>claude auth status</code></td>
              <td>Point at the words for the reason</td></tr>
        </table>

        <h3>If it does not work</h3>
        <ul>
          <li><b>Still "not signed in" after signing in:</b> the app looks again once the console window has closed.
              If that did not help, close and reopen the app.</li>
          <li><b>"Claude CLI not found" right after installing:</b> run <code>claude --version</code> in a new PowerShell
              window. If that fails too, run the installer again.</li>
          <li><b>Signed in, but every question fails:</b> check the plan (Free cannot use Claude Code)
              and that the network reaches <code>claude.ai</code>.</li>
          <li><b>Billing through an Anthropic Console account (API credit) instead of a plan:</b>
              <b>Login</b> signs in with a Claude plan. Run
              <code>claude auth login --console</code> in PowerShell instead.</li>
          <li><b>Another account:</b> click <b>Login</b> again and sign in with it.</li>
        </ul>
        </body>
        """

    def page_containers(self) -> str:
        return f"""
        {self._base_style()}
        <body>
        <h2>Containers</h2>
        <p>A container keeps the files of one job together, as a playlist keeps songs: the files stay where they are.
        <b>Containers</b>, at the bottom of the bar at the left, opens the panel.</p>

        <h3>Making one and filling it</h3>
        <ol>
          <li><b>New</b>, then a name. A good one tells system, subject and date:
              <code>Generator-Protection-2026-01-Trip</code>.</li>
          <li>Pick a file in File Search, then <b>Add file</b> over the files of the container.</li>
          <li><b>Remove</b> takes the file picked out of the container. The file itself is not touched.</li>
        </ol>

        <h3>Containers in containers</h3>
        <p>A right-click on a container offers:</p>
        <table>
          <tr><td><b>New Sub Container</b></td><td>Makes one inside it</td></tr>
          <tr><td><b>Rename</b></td><td>Changes its name</td></tr>
          <tr><td><b>Set Parent…</b></td><td>Puts it into another container</td></tr>
          <tr><td><b>Make Root</b></td><td>Takes it out of the one it is in</td></tr>
          <tr><td><b>Delete</b></td><td>Deletes the container and those inside it. No file on the disk is deleted</td></tr>
        </table>

        <h3>Seeing them</h3>
        <ul>
          <li>The three signs at the top show them as a list, or as a chart from top to bottom or from left to right.
              In a chart the wheel zooms and a click picks a container.</li>
          <li>The sign beside them gives the panel the whole window, and gives it back.</li>
          <li><b>Search containers…</b> keeps the names that match in the list, and marks them in a chart.</li>
          <li>A click on a file shows its pages in File Search, a double-click opens it. A right-click opens its folder
              or adds it, or all files of the container, to NotebookLM.</li>
        </ul>
        </body>
        """

    def page_notes(self) -> str:
        return f"""
        {self._base_style()}
        <body>
        <h2>Preview &amp; Notes</h2>
        <p>A PDF picked in <b>File Search</b> opens beside the list; <b>Preview</b>, over the list, shows or hides
        this side. Other kinds of file are not shown: double-click them.</p>

        <h3>Page</h3>
        <ul>
          <li>The pages of the file. <b>Find</b> (Ctrl+F) looks for words in it; right-click copies what is marked.</li>
        </ul>

        <h3>Notes</h3>
        <table>
          <tr><th>Button</th><th>What it does</th></tr>
          <tr><td><b>Size, B, I</b></td><td>The letters of what is marked: size, bold, italic</td></tr>
          <tr><td><b>Picture</b></td><td>Puts a picture into the notes</td></tr>
          <tr><td><b>Vietnamese</b></td><td>Translates the summary into Vietnamese, and back; the translation is kept.
              Needs a key in <b>Config LLM</b></td></tr>
          <tr><td><b>Summary</b></td><td>Lets NotebookLM summarize the file. The notebook made for it is deleted again</td></tr>
          <tr><td><b>Mind map</b></td><td>Lets NotebookLM draw a mind map of the file, or hides it. Beside it: draw it
              again, and open it in a window of its own</td></tr>
          <tr><td><b>Save notes</b></td><td>They are saved by themselves too, when another file is picked</td></tr>
        </table>
        <div class="hint">
          Notes belong to the <b>file</b>: one file in several containers has one set of notes.
          Summary and Mind map need you to be signed in to NotebookLM.
        </div>

        <h3>The mind map</h3>
        <ul>
          <li>Drag to move, the wheel zooms, <b>Fit</b> shows all of it. <b>Open all</b>, <b>Two levels</b> and
              <b>Close all</b> say how much is unfolded.</li>
          <li><b>Find in the map</b> marks the nodes that hold your words.</li>
          <li>A click on a node shows all that is known of it, with a question to the notebook about it, and the
              page it stands on when there is one.</li>
          <li>The map of a file is kept on this computer, so opening it again asks Google for nothing. One to keep in
              the notebook itself is made in <b>NotebookLM, Studio</b>.</li>
        </ul>

        <div class="ok">
          <b>A good note</b> has three parts: the <b>conclusion</b> in one to three lines, the <b>evidence</b>
          (a quotation, a picture, a trend), and the <b>next step</b>.
        </div>
        </body>
        """

    def page_duplicates(self) -> str:
        return f"""
        {self._base_style()}
        <body>
        <h2>Duplicates</h2>
        <p>Finds files with the same content, whatever their names, in the folder of File Search and in those inside it.</p>
        <ol>
          <li>Choose the folder in File Search.</li>
          <li><b>Tools</b>, then <b>Duplicates</b>. The groups come into the list of File Search, the one with the most
              copies first.</li>
          <li>Open the files of a group to see which to keep, by their folders and dates. Tick the others: a right-click
              deletes them.</li>
        </ol>
        <p>Files of the same name with another content are not duplicates, and are not listed.</p>
        <div class="warn">Every file is read whole, so a large folder takes long. Take one folder after another.</div>
        </body>
        """

    def page_batch_rename(self) -> str:
        return f"""
        {self._base_style()}
        <body>
        <h2>Batch Rename</h2>
        <p>Gives many files new names by one rule: words put before the name, words put after it, or words taken out.</p>
        <ol>
          <li><b>Tools</b>, then <b>List Files</b>: choose the folders. All their files are ticked at first.</li>
          <li>Untick the folder and tick the files to be renamed. A folder that is ticked itself counts as one thing,
              and is not renamed.</li>
          <li><b>Batch Rename</b>, fill in what you need, <b>Rename</b>.</li>
        </ol>
        <div class="warn">
          The files are renamed at once, and there is no way back. Try it on one or two files first, and make sure that
          no document or shortcut refers to the old names.
        </div>
        </body>
        """

    def page_index_search(self) -> str:
        return f"""
        {self._base_style()}
        <body>
        <h2>DB Search</h2>
        <p>Searches a database made with <b>Tools, Create DB</b>: the names of the files and the text of PDF, Word,
        Excel, PowerPoint and drawings, without opening the files. <b>Data Brain</b> can use the same database.</p>

        <h3>How to use it</h3>
        <ol>
          <li>At the left of the search box is the list of databases: one of them, or <b>All databases</b>. Its last
              line imports one (<code>.db</code>); the × beside a name takes it off the list, and the file stays.</li>
          <li>Type words, a KKS tag, a piece of equipment by its name or a switchboard and press Enter.</li>
          <li><b>Keyword</b> finds the words as they are written, <b>Semantic</b> what is meant, for databases that
              were made with Semantic ticked.</li>
          <li><b>Latest revision only</b> hides files that a later revision of the same document replaces.</li>
          <li>Click a document to see where the words stand on its page, double-click to open the file. A right-click
              copies its name.</li>
        </ol>

        <h3>The list</h3>
        <ul>
          <li>Each document has its title, its number and its revision, and at the right the pages the words were found
              on (slides in PowerPoint). Word and Excel files have no pages. Point at one for its folder and how its
              text was read.</li>
          <li>The coloured chips count what the documents are for, P&amp;ID, piping, logic and so on; a click shows only
              those. The order is by function, or the one picked at the right of the count.</li>
          <li>In grey: every word is there, but not together.</li>
          <li><b>Logic in the DCS</b> lists the signals whose names hold your words, when Data Brain has a folder of DCS
              logic.</li>
        </ul>
        <p>At most 500 documents are shown for each database; a line under the count says so when more matched.</p>

        <h3>A tag: what the plant's lists say of it</h3>
        <p>When you search a whole KKS tag, cards beside the list show what matters most about it: the power, voltage
        and current of a motor, what feeds it and through which breaker; the type, size, fail position and maker of a valve;
        the alarm and trip points of a measurement. Then its DCS logic: what stops it, keeps it from starting and
        starts it. Then the measurements on the machine, its spare parts and its data sheets. A value links to the page
        it comes from, and the number of a valve's <b>Maker's drawing</b> to the drawing, or to the list that gives the
        number where the library has no such drawing.
        <b>What if…</b> supposes something, such as a valve closed or a load, and tells what follows for certain. The
        sign at the top right copies the values.</p>

        <h3>Its spare parts</h3>
        <p>The card <b>Spare parts</b> lists what the plant's mandatory and strategic spare part lists give for the
        machine or the valve: each part with its material or part number, its size, its maker and the quantity listed
        for both units, which is not what the store has. A document number opens the drawing or the manual at the page
        that tells of the part, <b>Picture</b> the part's picture in the list, and the page at the right its row. Where
        there are many, the line at the top of the card looks through them: a part, a maker, a drawing. Parts listed
        without a KKS tag, most of those inside the steam turbine among them, are on no card.</p>

        <h3>KKS tags</h3>
        <p>A keyword that is a whole KKS tag with its unit prefix — <code>00</code>, <code>10</code> or
        <code>20</code>, e.g. <code>10HAC10</code> or <code>10HAC10 AA001</code> — also finds every document
        the tag appears in, however it is written there (<code>10HAC10AA001</code>,
        <code>10HAC10-AA001</code>), and the longer tags it begins: <code>10HAC10</code> finds
        <code>10HAC10AA001</code>.</p>

        <h3>The page window</h3>
        <p>Click a document and its page opens in a window of its own, with what you searched framed in red.
        The arrows beside <i>Page</i> turn the pages; those beside <i>Place</i>, there when it stands in several
        places, go from one to the next (<b>F3</b>, <b>Shift+F3</b>). <b>Ctrl + wheel</b> zooms, and the page moves
        when you drag it. While the window is open, the next document you click, or reach with the arrow keys, shows
        in it too; <b>Esc</b> closes it. Move it and size it as you like: it comes back the same. Word, Excel and
        PowerPoint files have no page to show: double-click them.</p>
        <p>Beside the page, the KKS tags on it are listed by what they are: pumps, valves, temperatures, pressures and
        so on. Click one to frame it and to see its cards. The arrow at the top of the cards goes back to what you
        searched.</p>

        <h3>The logic sheet window</h3>
        <p>A signal under <b>Logic in the DCS</b>, or a sheet number on the card <b>DCS logic</b>, opens the sheet of
        the DCS design that makes the signal, the signal marked in orange; a signal's name on the card goes on to that
        signal's own cards. A row at either edge of the
        sheet goes to the sheet it comes from or goes to, as on the printed sheet (a menu asks which when there are
        several); <b>Alt+Left</b> and <b>Alt+Right</b> go back and forth, and a right-click on a row shows its signal
        on the cards. <b>Ctrl + wheel</b> zooms, and the sheet moves when you drag it.</p>
        <p><b>Simulate</b> shows a value on every wire: green is 1, grey 0, dashed amber not known, violet a
        figure. Click a value or a wire to turn it over, click again to give it back to the logic; click a figure
        to type one; right-click for the choices. What you set is followed through all the controllers, and stays
        as you go from sheet to sheet: <b>Changed</b> lists what the last click moved anywhere. <b>Run time</b>,
        <b>Next timer</b> and <b>+10 s</b> let the timers run; <b>Reset</b> starts over. Inputs that nothing
        states are taken as 0 and a figure stays unknown until you type it, so this is a bench for trying the
        logic, not the state of the plant. An operator station (MV, SV) is worked out once something you do
        reaches it: it starts in automatic and adds <b>DLT MV</b> to its output each half second. Integrals, lags,
        lead/lags, derivatives, rate limiters and PIDs move as time runs. No valve or motor answers a command,
        and no measurement follows one: set them yourself.</p>
        <p><b>Start from…</b> has the simulation begin with the plant as it was recorded at a moment you choose, once
        its history is loaded (<b>Tools, Load Data</b>). Measurements, modes, valve positions and controller outputs
        then stand as they did, and <b>Reset</b> goes back to that moment. What was not recorded is worked out by the
        logic, and what follows is the logic's answer, not what the plant did next.</p>
        <p><b>Click a block</b> to see what it does as the manual describes it, its settings with their defaults
        and ranges, the curve of a function generator or the wave of a timer, and its pins. With
        <b>Simulate</b> on, the pins show their values, double-clicking a setting tries another value
        (<b>As designed</b> takes it back), and the output of a station or an integral can be started at a figure. The design
        databases are never changed.</p>

        <h3>Equipment by its name</h3>
        <p>Words that are the name of equipment, in English, in Vietnamese or as the DCS abbreviates it
        (<code>condensate extraction pump</code>, <code>CEP A</code>), list the equipment called that beside the
        documents: machines first, then valves, measurements and pipes. A click on a tag shows its cards, and the
        arrow at the top goes back. The names are those of the equipment, motor, valve, instrument, line, load, set
        point and I/O lists, mostly written in Unit 1's numbers; <b>Unit 2</b> beside a row opens the same item of
        the other unit. The lists are read once, in the background, the first time the tab is shown with a database,
        and again when the database has changed; until then a line says so.</p>

        <h3>A switchboard: what it feeds</h3>
        <p>Search a board's code (<code>10BFD01</code>) or name (<code>MCC-STG-1B</code>) and
        the cards list its loads from the board's pages of the Electrical Load List, each with its
        rating, its breaker from the single line diagrams and its drawer from a cable list, every value
        with the page it came from. Above them, what feeds the board and through which breaker. Loads that
        only another list puts on the board are listed apart, saying which list does: when the lists
        disagree, both are shown. A section's code (<code>10BFD04</code>) marks that section's loads with ▸.
        Breakers with no load read above them — spares, the incomer, or a label OCR did not read — are
        listed at the end. A breaker in amber is written on its diagram with another board's code. Click a
        load's tag for everything the lists say about its supply.</p>

        <div class="warn">
          <b>Older databases are skipped.</b> A database from <code>create_index2.1.py</code> (such as
          <code>AB Drawings.db</code>), or from Create DB before page numbers, revisions and KKS tags were
          indexed, is not searched. DB Search says so once per session and offers to remove it from the list;
          the file itself is never changed. Databases are always opened read-only.
        </div>
        <div class="hint">
          The list of imported databases is remembered between sessions (in <code>db_list.json</code>).
        </div>

        </body>
        """

    def page_create_db(self) -> str:
        return f"""
        {self._base_style()}
        <body>
        <h2>Create DB</h2>
        <p><b>Tools, Create DB</b> reads a folder of documents into a database, for <b>DB Search</b> and
        <b>Data Brain</b>.</p>
        <ol>
          <li>The button under <b>Database</b> makes a new one or opens one. The same menu writes the library report and
              changes the base path of a database whose folder has moved.</li>
          <li>Choose the folder. <b>Scan</b> counts its files by kind; a click on a kind lists them, or builds a database of
              them alone.</li>
          <li>Tick what is wanted and press <b>Start</b>. The bar says how far it is, <b>Pages being read</b> shows the
              pages. <b>Stop</b> ends after the file being read, and nothing read is lost.</li>
          <li>Import the file in DB Search.</li>
        </ol>
        <ul>
          <li><b>Incremental</b>: read only what is new or has changed. A file deleted from the folder leaves the database.</li>
          <li><b>OCR for scanned PDFs</b>, <b>OCR drawings</b>: read scans, and the tags drawn on drawings. Slow, and only
              worth it with an NVIDIA graphics card.</li>
          <li><b>Semantic</b>: for the search by meaning.</li>
        </ul>
        <p>The window can stay open while you work in the app, and a build goes on when it is closed by mistake: the app
        shows it again before it ends. <b>Search</b> in it looks through the database being made.</p>

        <h3>Damaged text layers</h3>
        <p>Some PDFs look right but copy as nonsense (<code>GLVFKDUJH</code> for <i>discharge</i>), so a
        search never found those pages. Create DB now decodes them, and reads by OCR the ones it cannot.
        For a database built earlier, run Create DB once with <b>Incremental</b> and <b>OCR</b> ticked:
        only the damaged pages are read again, and the Done message says how many.</p>

        <h3>Text in pictures</h3>
        <p>A table pasted on a drawing as a picture, a slide that is one picture, a screen in a Word or
        PowerPoint file: a search never found what they say. With <b>OCR</b> ticked, on a computer with an
        NVIDIA graphics card, Create DB now reads them: on drawings of A3 and larger, on pages that are a
        picture with a little text beside it, and in Word and PowerPoint files. For a database built
        earlier, run Create DB once with <b>Incremental</b>, <b>OCR</b> and <b>OCR drawings</b> ticked:
        what the database holds stays, and what was missing is added. Pictures among the text of smaller
        pages are not read.</p>

        <h3>Reading old scans again</h3>
        <p>Scanned pages are now read by a better OCR model (PP-OCRv6). A database built earlier keeps
        what the older one read until you tick <b>Read old scans again</b> in Create DB, with
        <b>Incremental</b> and <b>OCR</b> ticked: its scanned pages are read again and put in place,
        drawings and text pages are left as they are. It reads about 2,000 pages an hour on an RTX 4060,
        so run it overnight and press <b>Stop</b> in the morning: the pages read are kept, and the next
        build with it ticked carries on. The Done message says how many documents are left.</p>

        <h3>Library report</h3>
        <p><b>Tools → Create DB → Library report</b> writes an Excel workbook about the folder a database
        was built from: the files kept twice (which copy to keep, and the folders that are mostly copies),
        the files the build cannot read (archives, older Office formats, videos), the pages search cannot
        find (scanned pages OCR did not read, damaged text layers no build has read yet) and the
        files with no document number, each with what to do. It reads the database and the folder and
        changes nothing. A file deleted from the folder leaves the database at the next build.</p>
        </body>
        """

    def page_tools(self) -> str:
        return f"""
        {self._base_style()}
        <body>
        <h2>Tools and Add-ons</h2>

        <h3>Tools</h3>
        <table>
          <tr><th>Button</th><th>What it does</th></tr>
          <tr><td><b>Duplicates</b></td><td>Finds files with the same content in the folder of File Search</td></tr>
          <tr><td><b>List Files</b></td><td>Lists the files of one or more folders as a tree, to copy their paths, rename or
              delete them, or to add the folders to those searched</td></tr>
          <tr><td><b>Sync Folders</b></td><td>Shows two folders side by side and copies what is new from the first to the second</td></tr>
          <tr><td><b>Open Notes</b></td><td>Opens <code>Notes.xlsm</code>, a notebook in Excel. The notes on a PDF are another
              thing: they stand beside its pages in File Search</td></tr>
          <tr><td><b>Hyperlink Notes</b></td><td>Puts links to the ticked files into a cell of <code>Notes.xlsm</code></td></tr>
          <tr><td><b>Google Sheet</b></td><td>Compares two tabs of a Google Sheet that anyone with the link can read. With a
              key it lists the tabs by itself</td></tr>
          <tr><td><b>Create DB</b></td><td>Makes the databases that DB Search and Data Brain read</td></tr>
          <tr><td><b>LOTO Drawings</b></td><td>Choose an isolation list, as the PDF the LOTO system prints or as an Excel list
              (step, KKS, name, position before, position under LOTO). The app finds the drawings in the database of DB Search,
              marks the step numbers on them and opens the PDF; it is kept in <code>app_data\\reports</code>. A Unit 2 valve
              with no drawing of its own is shown on Unit 1's, and the PDF says so; a breaker never is. It only helps to
              find things: it does not check whether the isolation is complete. A scanned list cannot be read</td></tr>
          <tr><td><b>Load Data</b></td><td>Loads what the plant recorded: history files of the operator stations
              (<code>HD20231011_150000GMT.DSH</code>, one an hour), as many at once as you like. They are then kept in the
              app, about 14 MB an hour, and the files are not needed any more. Choose a period, find signals by name or
              KKS tag and tick up to 12 of them: they are drawn with their alarm and trip levels, as in Trend Data. Times
              are the plant's; those in the file names are GMT, seven hours behind. <i>Steady</i> marks a signal that did
              not change. A supposed case in <b>Ask</b>, and <b>Simulate</b> on a logic sheet, can start from any
              moment of it</td></tr>
        </table>

        <h3>Add-ons</h3>
        <p><b>Add a program</b> puts a program of yours (a CAD viewer, a PDF tool, Notepad++…) into the panel; a click
        starts it. A right-click and <b>Release</b> take it out again.</p>
        </body>
        """

    def page_notebooklm(self) -> str:
        return f"""
        {self._base_style()}
        <body>
        <h2>NotebookLM</h2>
        <p>The notebooks of your Google account, asked from here.</p>

        <h3>Signing in</h3>
        <ol>
          <li><b>Log in</b>, top right: a browser window opens. Sign in to Google until it shows your notebooks.</li>
          <li><b>Save login</b> in the app. It is remembered; <b>Switch account</b> signs in with another one.</li>
        </ol>
        <p>When Google asks for one more step (a code, a selfie), do it in that window and press <b>Save login</b> again.</p>

        <h3>The notebooks</h3>
        <ul>
          <li>Click one to open it. Click its <b>picture</b> to tick it: a question then goes to all that are ticked, and
              <b>Merge…</b> makes one new notebook of their files.</li>
          <li><b>New notebook</b> makes one, <b>Upload a folder…</b> makes them of all the documents in a folder, 100 in
              each. Files can also come from File Search and from a container, with a right-click.</li>
          <li>A right-click renames or deletes a notebook (<b>F2</b>, <b>Delete</b>).</li>
        </ul>

        <h3>Asking</h3>
        <ul>
          <li>Each notebook has a conversation of its own. While one is answering you can ask another.</li>
          <li>A number in the answer is a source: a click opens the file at that page when it is on this computer.
              The passages stand under the answer.</li>
          <li>Under each answer: <b>Save as note</b> keeps it in the notebook, <b>Save to Obsidian</b> writes it into your
              vault, <b>Open the table in Excel</b> is there when it has one. A right-click on the first two offers more.</li>
          <li><b>Ask next</b> suggests questions; a click asks one.</li>
          <li>The picture button, or Ctrl+V, adds a picture to a question. Vision AI reads it, with a key in
              <b>Config LLM</b>.</li>
        </ul>

        <h3>Sources</h3>
        <ul>
          <li><b>Add files…</b> adds PDF, Word, text and other files. With <b>Vision AI</b> ticked, pages of a PDF that are
              drawings are also described by a model that sees them; pages with text are read as they are, which costs
              nothing.</li>
          <li>The ticks say which sources the <b>Studio</b> works from. A question always goes to all of them.</li>
          <li>A right-click shows a source's text as Google has read it, draws a mind map of it or deletes it.</li>
        </ul>

        <h3>Studio</h3>
        <ul>
          <li>One click makes a mind map, a briefing, a study guide, flashcards, a quiz, a data table, an infographic,
              slides or an audio talk from the sources that are ticked. It is made at Google and kept in the notebook;
              you can go on working, and the app says when it is ready.</li>
          <li>Below stands all that was made, and the notes. A click opens one, a right-click offers the rest. A note can
              be made a source.</li>
        </ul>
        <div class="hint">
          <b>A mind map in three ways:</b> of the PDF beside File Search, or of one source here with a right-click, for a
          look at it now; with the Studio, to keep it in the notebook.
        </div>

        <h3>The language</h3>
        <p>Beside the account: what NotebookLM writes in. It counts for all your notebooks.</p>

        <h3>Config LLM: translation and Vision AI</h3>
        <p><b>Config LLM</b>, at the bottom of the bar at the left, holds the keys and the models:</p>
        <table>
          <tr><th>Provider</th><th>What it is good for</th></tr>
          <tr><td>Gemini</td><td>Text and pictures: the first choice for Vision AI</td></tr>
          <tr><td>Groq</td><td>Fast, text only: it takes no pictures</td></tr>
          <tr><td>OpenRouter</td><td>Has free models, also for pictures</td></tr>
          <tr><td>Ollama</td><td>Runs on this computer: no key, no internet</td></tr>
        </table>
        <div class="hint">Providers withdraw models from time to time. When one answers <code>404 model not found</code>,
        choose another there. The settings are in <code>app_data\\llm_config.json</code>.</div>
        </body>
        """

    def page_shortcuts(self) -> str:
        return f"""
        {self._base_style()}
        <body>
        <h2>Keys and mouse</h2>
        <table>
          <tr><th>Where</th><th>Keys</th><th>What they do</th></tr>
          <tr><td rowspan="2">Everywhere</td><td>F1</td><td>This guide</td></tr>
          <tr><td>Ctrl+Tab, Ctrl+Shift+Tab</td><td>The next tab, the one before</td></tr>
          <tr><td rowspan="3">File Search</td><td>Space, or a click on the picture</td><td>Tick a file</td></tr>
          <tr><td>Ctrl+A, Ctrl+Shift+A</td><td>Tick all, tick none</td></tr>
          <tr><td>Ctrl+F</td><td>Find words in the PDF shown</td></tr>
          <tr><td rowspan="2">DB Search</td><td>Up, Down</td><td>The next document; its page follows while the page window is open</td></tr>
          <tr><td>Enter, Esc</td><td>Open its page, close it</td></tr>
          <tr><td>Page window</td><td>Page Up, Page Down, F3, Shift+F3, Ctrl + wheel</td><td>Turn the page, the next place, zoom</td></tr>
          <tr><td>Logic sheet</td><td>Alt+Left, Alt+Right, Ctrl+0, Ctrl + wheel</td><td>Back, forth, the whole width, zoom</td></tr>
          <tr><td>Data Brain</td><td>Enter, Ctrl+V</td><td>Send, attach what was copied</td></tr>
          <tr><td>NotebookLM</td><td>F2, Delete</td><td>Rename, delete the notebook picked</td></tr>
        </table>
        <ul>
          <li><b>Double-click</b> opens a file in its own program, <b>right-click</b> shows what else can be done.</li>
          <li><b>Drag the gap</b> between a list and what stands beside it to share the width; the small arrow in it folds
              the list away.</li>
        </ul>
        </body>
        """

    def page_workflow_templates(self) -> str:
        return f"""
        {self._base_style()}
        <body>
        <h2>Workflow templates</h2>

        <h3>A trip or an alarm</h3>
        <ol>
          <li>Search the tag or the protection: <code>87G</code>, <code>UAT</code>, <code>10LCB10</code>.</li>
          <li>Make a container: <code>Trip-2026-01-15-Shift-A</code>.</li>
          <li>Put into it the single line diagram, the trip logic, the event log, the procedure and earlier reports.</li>
          <li>Write into the notes: symptom, evidence, hypothesis, action.</li>
          <li><b>Data Brain</b>, <b>Diagnose</b>: describe the symptom and look through the causes with their evidence, then
              <b>Write the KV-OP report</b> for a first draft.</li>
        </ol>

        <h3>Commissioning or a test</h3>
        <ol>
          <li>Make a container for each: <code>Commissioning-Boiler-Hydrotest</code>.</li>
          <li>Put into it the procedure, the data sheets, the inspection plan, the forms and the drawings.</li>
          <li>Keep the checklist and the acceptance criteria in the notes.</li>
        </ol>

        <h3>Tidying documents</h3>
        <ol>
          <li><b>Duplicates</b>, one folder after another.</li>
          <li>Keep the latest revision, or the copy that has the proper name.</li>
          <li><b>Batch Rename</b> makes the names alike.</li>
        </ol>
        </body>
        """

    def page_troubleshooting(self) -> str:
        return f"""
        {self._base_style()}
        <body>
        <h2>Troubleshooting</h2>

        <h3>A search finds nothing</h3>
        <ul>
          <li><b>File Search</b>: look whether the right folder is chosen. Then type less of the name, or
              <code>@</code> before it.</li>
          <li><b>DB Search</b>: it knows only what was read into the database. A file added since needs <b>Create DB</b> with
              <b>Incremental</b>, a scan needs it with OCR.</li>
        </ul>

        <h3>Data Brain does not answer</h3>
        <ul>
          <li>Top right it says <b>not signed in</b>: click <b>Login</b> and sign in, in the console window that opens.</li>
          <li>It says <b>Claude CLI not found</b>: see <b>Data Brain: install and sign in</b>.</li>
          <li>Top left it says <b>No document DB</b>: click it and choose a database made with <b>Tools, Create DB</b>. One
              made with the old <code>create_index2.1.py</code>, such as <code>AB Drawings.db</code>, cannot be used.</li>
        </ul>

        <h3>NotebookLM says that the sign-in has expired</h3>
        <p>Google ends a sign-in after some time, or when the password changes. Click <b>Log in</b> and sign in again.</p>

        <h3>Notes are not kept, or a picture does not show</h3>
        <ul>
          <li>The app writes into the folder <code>app_data</code> beside it. In a folder that is read-only nothing is kept.</li>
          <li>Make a very large picture smaller before you put it in.</li>
        </ul>
        </body>
        """
