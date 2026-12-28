"""Simple interactive mode for Clausi CLI - numbered menu like Claude Code planning."""

import os
import subprocess
import sys
from pathlib import Path
from rich.console import Console
from rich.prompt import Prompt, Confirm
import questionary
from questionary import Style
import yaml

# Import regulations utilities
from clausi.utils import regulations as regs_module
from clausi.utils.emoji import get as emoji

console = Console()

# Template for new custom regulations
CUSTOM_REGULATION_TEMPLATE = '''name: "{name}"
description: "{description}"
version: "1.0"

clauses:
  - id: "{code}-001"
    title: "Example Requirement"
    description: "Description of this compliance requirement"
    requirements:
      - "First specific requirement to check"
      - "Second specific requirement to check"
    severity: "high"

  - id: "{code}-002"
    title: "Another Requirement"
    description: "Description of another compliance requirement"
    requirements:
      - "Requirement details here"
    severity: "warning"
'''


def open_native_file_dialog() -> str | None:
    """Open native OS file explorer dialog to select a folder.

    Works on Windows, macOS, and Linux.
    Returns the selected path or None if cancelled.
    """
    try:
        # Import tkinter (comes with Python)
        import tkinter as tk
        from tkinter import filedialog

        # Create a hidden root window
        root = tk.Tk()
        root.withdraw()  # Hide the main window
        root.attributes('-topmost', True)  # Bring dialog to front

        # Open folder selection dialog
        folder_path = filedialog.askdirectory(
            title="Select Project Folder",
            initialdir=os.getcwd()
        )

        root.destroy()

        return folder_path if folder_path else None

    except ImportError:
        console.print("[yellow]Native file dialog not available (tkinter not installed)[/yellow]")
        console.print("[dim]Falling back to terminal browser...[/dim]")
        return None
    except Exception as e:
        console.print(f"[yellow]Could not open file dialog: {e}[/yellow]")
        console.print("[dim]Falling back to terminal browser...[/dim]")
        return None

def run_clausi(args) -> int:
    """Run a clausi command with this same Python and return its exit code.

    Shelling out to a bare "clausi" needed the entry point on PATH (it is not,
    in an unactivated venv) and a shell-quoted command line (a path with a
    quote or "&" broke it). An argument list run by sys.executable needs neither.
    """
    return subprocess.run([sys.executable, "-m", "clausi", *args]).returncode


def show_command(args) -> str:
    """The equivalent command a user could type, for the "Running:" line."""
    import shlex
    return "clausi " + " ".join(shlex.quote(str(a)) for a in args)


# Custom style for questionary prompts
custom_style = Style([
    ('qmark', 'fg:cyan bold'),
    ('question', 'bold'),
    ('answer', 'fg:cyan'),
    ('pointer', 'fg:cyan bold'),
    ('highlighted', 'fg:cyan bold'),
    ('selected', 'fg:cyan'),
])


class ClausInteractiveTUI:
    """Simple interactive Clausi interface with numbered menu."""

    def __init__(self):
        self.running = True
        self.last_scan_path = None  # Last scanned project, offered when opening a report

    def run(self):
        """Run the interactive session."""
        console.print("\n[bold cyan]Clausi[/bold cyan] - Check code for potential compliance gaps\n")

        while self.running:
            choice = self.show_main_menu()

            # Handle user cancellation (Ctrl+C or ESC)
            if choice is None:
                console.print("\n[dim]Goodbye![/dim]\n")
                break

            if choice == "Scan a project for compliance":
                self.scan_wizard()
            elif choice == "Generate documentation":
                self.docs_wizard()
            elif choice == "Open the latest report":
                self.view_remediation_guide()
            elif choice == "View configuration":
                run_clausi(["config", "show"])
                console.print()
            elif choice == "List available AI models":
                run_clausi(["models", "list"])
                console.print()
            elif choice == "Run setup wizard":
                run_clausi(["setup"])
                console.print()
            elif choice == "Show help":
                run_clausi(["--help"])
                console.print()
            elif choice == "Exit Clausi":
                console.print("\n[dim]Goodbye![/dim]\n")
                self.running = False

    def show_main_menu(self):
        """Display the main menu with arrow key navigation and number shortcuts."""
        choices = [
            questionary.Choice("Scan a project for compliance", shortcut_key="1"),
            questionary.Choice("Generate documentation", shortcut_key="2"),
            questionary.Choice("Open the latest report", shortcut_key="3"),
            questionary.Choice("View configuration", shortcut_key="4"),
            questionary.Choice("List available AI models", shortcut_key="5"),
            questionary.Choice("Run setup wizard", shortcut_key="6"),
            questionary.Choice("Show help", shortcut_key="7"),
            questionary.Choice("Exit Clausi", shortcut_key="8")
        ]
        result = questionary.select(
            "What would you like to do?",
            choices=choices,
            qmark="",
            pointer="→",
            use_shortcuts=True
        ).ask()
        return result if result else None

    def find_remediation_files(self, project_path: str = None) -> list[Path]:
        """The latest report for each regulation scanned in a project.

        A scan writes into <project>/clausi/reports (or the configured
        report.output_dir), nested one folder per regulation when it covered
        several. Prefers report.pdf, else findings.md. The old lookup searched
        clausi/<reg>/latest/REMEDIATION.md, a layout the CLI stopped writing,
        so it never found anything after a scan.
        """
        from clausi.utils import config as config_module

        project = Path(project_path) if project_path else Path.cwd()
        configured = ((config_module.load_config() or {}).get("report") or {}).get("output_dir")
        reports_dir = Path(configured or "clausi/reports")
        if not reports_dir.is_absolute():
            reports_dir = project / reports_dir
        if not reports_dir.is_dir():
            return []

        def best(folder: Path):
            for name in ("report.pdf", "findings.md"):
                if (folder / name).is_file():
                    return folder / name
            return None

        found = [best(reports_dir)]
        found += [best(sub) for sub in sorted(reports_dir.iterdir()) if sub.is_dir()]
        return [f for f in found if f is not None]

    def open_file(self, file_path: Path):
        """Open a file in the default system application."""
        try:
            if sys.platform == 'win32':
                os.startfile(str(file_path))
            elif sys.platform == 'darwin':
                subprocess.run(["open", str(file_path)])
            else:
                subprocess.run(["xdg-open", str(file_path)])
            console.print(f"[green]{emoji('check')}[/green] Opened: {file_path}")
        except Exception as e:
            console.print(f"[red]Error opening file: {e}[/red]")
            console.print(f"[dim]File location: {file_path}[/dim]")

    def view_remediation_guide(self, project_path: str = None):
        """Open the latest scan report for a project.

        If project_path is provided, looks there. Otherwise prompts user.
        """
        console.print("\n[bold cyan]Open Latest Report[/bold cyan]\n")

        # If no project path, ask user to select
        if not project_path:
            # Check if we have a last scanned path
            if self.last_scan_path:
                use_last = questionary.confirm(
                    f"Use last scanned project? ({self.last_scan_path})",
                    default=True
                ).ask()
                if use_last:
                    project_path = self.last_scan_path

            if not project_path:
                project_path = self.select_path()
                if project_path is None:
                    console.print("[yellow]Cancelled[/yellow]\n")
                    return

        # Find remediation files
        remediation_files = self.find_remediation_files(project_path)

        if not remediation_files:
            console.print("[yellow]No reports found for this project.[/yellow]")
            console.print("[dim]Run a compliance scan first.[/dim]\n")
            return

        # If multiple files, let user choose
        if len(remediation_files) == 1:
            self.open_file(remediation_files[0])
        else:
            # Build choices from file paths with number shortcuts
            # Note: questionary shortcuts only support single characters (1-9)
            def make_choice(text, shortcut_num):
                if shortcut_num <= 9:
                    return questionary.Choice(text, shortcut_key=str(shortcut_num))
                return questionary.Choice(text)

            choices = []
            file_mapping = {}
            num = 1
            for f in remediation_files:
                # reports/<REG>/report.pdf -> REG; a single-regulation report sits in reports/
                reg_name = "Report" if f.parent.name == "reports" else f.parent.name.upper()
                choices.append(make_choice(reg_name, num))
                file_mapping[reg_name] = f
                num += 1
            choices.append(make_choice("Open all", num))
            choices.append(make_choice("Cancel", num + 1))

            choice = questionary.select(
                "Reports for several regulations. Open which?",
                choices=choices,
                qmark="",
                pointer="→",
                use_shortcuts=True
            ).ask()

            if choice is None or choice == "Cancel":
                console.print("[yellow]Cancelled[/yellow]\n")
                return

            if choice == "Open all":
                for f in remediation_files:
                    self.open_file(f)
            elif choice in file_mapping:
                self.open_file(file_mapping[choice])

        console.print()


    def browse_directory(self, start_path: str = ".") -> str | None:
        """Interactive directory browser similar to Claude Code.

        Returns the selected path or None if cancelled.
        """
        current_path = Path(start_path).resolve()

        while True:
            # Build directory choices
            choices = []

            # Add parent directory option (unless at root)
            if current_path.parent != current_path:
                choices.append(".. (parent directory)")

            # Add current directory selection option
            choices.append(f"[Select this folder: {current_path.name or current_path}]")

            # Add subdirectories
            try:
                subdirs = sorted([
                    d.name + "/" for d in current_path.iterdir()
                    if d.is_dir() and not d.name.startswith('.')
                ])
                choices.extend(subdirs)
            except PermissionError:
                console.print("[yellow]Permission denied for some directories[/yellow]")

            # Show current location
            console.print(f"\n[dim]Current: {current_path}[/dim]")

            selection = questionary.select(
                "Select a directory:",
                choices=choices,
                qmark="",
                pointer="→",
                style=custom_style
            ).ask()

            if selection is None:
                return None

            if selection == ".. (parent directory)":
                current_path = current_path.parent
            elif selection.startswith("[Select this folder:"):
                return str(current_path)
            else:
                # Navigate into selected subdirectory (remove trailing /)
                current_path = current_path / selection.rstrip("/")

    def select_path(self) -> str | None:
        """Let user choose how to specify the path to scan.

        Returns the selected path or None if cancelled.
        """
        choices = [
            questionary.Choice(f"This folder ({Path.cwd().name or Path.cwd()})", value=".", shortcut_key="1"),
            questionary.Choice("Open file explorer...", shortcut_key="2"),
            questionary.Choice("Browse in terminal...", shortcut_key="3"),
            questionary.Choice("Type path manually", shortcut_key="4")
        ]

        choice = questionary.select(
            "Select project location:",
            choices=choices,
            qmark="",
            pointer="→",
            style=custom_style,
            use_shortcuts=True
        ).ask()

        if choice is None:
            return None

        if choice == ".":
            return "."
        elif choice == "Open file explorer...":
            # Try native file dialog first
            path = open_native_file_dialog()
            if path:
                return path
            # Fall back to terminal browser if native dialog fails
            console.print("[dim]Opening terminal browser instead...[/dim]")
            return self.browse_directory()
        elif choice == "Browse in terminal...":
            return self.browse_directory()
        else:
            # Manual path entry with autocomplete
            path = questionary.path(
                "Enter path to scan:",
                only_directories=True,
                style=custom_style
            ).ask()
            return path

    def create_custom_regulation(self, project_path: str = None) -> str | None:
        """Create a new custom regulation from template.

        Returns the regulation code if created, None otherwise.
        """
        console.print("\n[bold cyan]Create Custom Regulation[/bold cyan]\n")

        # Get regulation details using Rich prompts (works better on Windows)
        reg_name = Prompt.ask(
            "[cyan]Regulation name[/cyan] (e.g., 'Company Security Policy')"
        )

        if not reg_name or not reg_name.strip():
            console.print("[yellow]Cancelled[/yellow]")
            return None

        reg_name = reg_name.strip()

        reg_description = Prompt.ask(
            "[cyan]Brief description[/cyan]",
            default=f"Custom compliance requirements for {reg_name}"
        )

        if reg_description is None:
            console.print("[yellow]Cancelled[/yellow]")
            return None

        # Generate code from name (e.g., "Company Security Policy" -> "COMPANY-SECURITY-POLICY")
        reg_code = reg_name.upper().replace(" ", "-").replace("_", "-")
        reg_code = ''.join(c for c in reg_code if c.isalnum() or c == '-')

        # Ask where to save
        save_choices = [
            "1. Global (~/.clausi/custom_regulations/)",
            "2. Project-specific (.clausi/regulations/)"
        ]

        if project_path:
            save_choice = questionary.select(
                "Where to save?",
                choices=save_choices,
                qmark="",
                pointer="→"
            ).ask()
        else:
            save_choice = save_choices[0]  # Default to global if no project

        if save_choice is None:
            console.print("[yellow]Cancelled[/yellow]")
            return None

        # Determine save path
        if "Global" in save_choice:
            save_dir = Path.home() / ".clausi" / "custom_regulations"
        else:
            save_dir = Path(project_path) / ".clausi" / "regulations"

        save_dir.mkdir(parents=True, exist_ok=True)

        # Create filename from code
        filename = reg_code.lower() + ".yml"
        file_path = save_dir / filename

        # Check if already exists
        if file_path.exists():
            overwrite = questionary.confirm(
                f"File {filename} already exists. Overwrite?",
                default=False
            ).ask()
            if not overwrite:
                console.print("[yellow]Cancelled[/yellow]")
                return None

        # Generate content from template
        content = CUSTOM_REGULATION_TEMPLATE.format(
            name=reg_name,
            description=reg_description,
            code=reg_code
        )

        # Write file
        try:
            with open(file_path, 'w') as f:
                f.write(content)
            console.print(f"\n[green]{emoji('check')}[/green] Created: {file_path}")
            console.print(f"[dim]Edit this file to add your compliance requirements.[/dim]")

            # Ask if they want to open the file
            open_file = questionary.confirm(
                "Open file in default editor?",
                default=True
            ).ask()

            if open_file:
                if sys.platform == 'win32':
                    os.startfile(str(file_path))
                elif sys.platform == 'darwin':
                    subprocess.run(["open", str(file_path)])
                else:
                    subprocess.run(["xdg-open", str(file_path)])

            return reg_code

        except Exception as e:
            console.print(f"[red]Error creating file: {e}[/red]")
            return None

    def select_regulations(self, project_path: str = None) -> list[str] | None:
        """Interactive regulation selection - simple single-select with advanced multi-select option.

        Returns list of selected regulation codes, or None if cancelled.
        """
        # Fetch built-in and discover custom regulations
        built_in_regs = regs_module.get_regulations()
        custom_regs = regs_module.discover_custom_regulations(
            project_path=Path(project_path) if project_path else None
        )

        # Build simple choices - one regulation at a time with number shortcuts
        # Note: questionary shortcuts only support single characters (1-9)
        choices = []
        reg_mapping = {}  # Display text -> code
        num = 1

        def make_choice(text, shortcut_num):
            """Create choice with shortcut only if num <= 9"""
            if shortcut_num <= 9:
                return questionary.Choice(text, shortcut_key=str(shortcut_num))
            else:
                return questionary.Choice(text)  # No shortcut for 10+

        # Add built-in regulations with friendly names
        friendly_names = {
            "EU-AIA": "EU AI Act (EU-AIA)",
            "GDPR": "GDPR",
            "ISO-42001": "ISO 42001",
            "HIPAA": "HIPAA",
            "SOC2": "SOC 2"
        }

        for code in built_in_regs.keys():
            name = friendly_names.get(code, code)
            choices.append(make_choice(name, num))
            reg_mapping[name] = code
            num += 1

        # Add custom regulations
        if custom_regs:
            for code, path in custom_regs.items():
                reg_data = regs_module.load_custom_regulation(path)
                name = reg_data.get('name', code) if reg_data else code
                display = f"[Custom] {name}"
                choices.append(make_choice(display, num))
                reg_mapping[display] = code
                num += 1

        # Add create custom option
        create_custom_display = "Create new custom regulation"
        choices.append(make_choice(create_custom_display, num))
        num += 1

        # Add separator and advanced option
        choices.append(questionary.Separator("── Advanced ──"))
        multi_reg_display = "Scan multiple regulations"
        choices.append(make_choice(multi_reg_display, num))

        result = questionary.select(
            "Select regulation to scan against:",
            choices=choices,
            qmark="",
            pointer="→",
            style=custom_style,
            use_shortcuts=True
        ).ask()

        if result is None:
            return None

        # Handle special options
        if "Create new custom regulation" in result:
            new_code = self.create_custom_regulation(project_path)
            if new_code:
                console.print(f"\n[green]{emoji('check')}[/green] Custom regulation '{new_code}' created!")
                return [new_code]
            return None

        if "Scan multiple regulations" in result:
            return self._select_multiple_regulations(built_in_regs, custom_regs)

        # Return single selected regulation
        if result in reg_mapping:
            return [reg_mapping[result]]

        return None

    def _select_multiple_regulations(self, built_in_regs: dict, custom_regs: dict) -> list[str] | None:
        """Advanced multi-select for scanning multiple regulations at once."""
        # Show warning
        console.print("\n[yellow]Note:[/yellow] Multi-regulation scans generate separate reports per regulation")
        console.print("[yellow]and may increase scan time and cost.[/yellow]\n")

        # Build checkbox choices
        choices = []
        reg_mapping = {}

        friendly_names = {
            "EU-AIA": "EU AI Act",
            "GDPR": "GDPR",
            "ISO-42001": "ISO 42001",
            "HIPAA": "HIPAA",
            "SOC2": "SOC 2"
        }

        for code in built_in_regs.keys():
            display = friendly_names.get(code, code)
            choices.append(questionary.Choice(display, value=code))

        # Add custom regulations
        if custom_regs:
            for code, path in custom_regs.items():
                reg_data = regs_module.load_custom_regulation(path)
                name = reg_data.get('name', code) if reg_data else code
                choices.append(questionary.Choice(f"[Custom] {name}", value=code))

        selected = questionary.checkbox(
            "Select multiple regulations (Space to toggle, Enter to confirm):",
            choices=choices,
            qmark="",
            style=custom_style
        ).ask()

        if selected is None or len(selected) == 0:
            console.print("[yellow]No regulations selected[/yellow]")
            return None

        return selected

    def _choose_provider(self):
        """Which of the user's own AIs runs the work: an installed agent CLI or an API key.

        Returns "claude-code", "codex", "claude", "openai", or None if cancelled.
        Agent CLIs already on this machine come first and use their configured credentials.
        """
        from clausi.core.ai_provider import LOCAL_AGENT_PROVIDERS

        options = [
            (f"{local_cls.friendly_name} on this machine (configured credentials and billing)", name)
            for name, local_cls in LOCAL_AGENT_PROVIDERS.items() if local_cls.is_available()
        ]
        options += [
            ("Claude with your Anthropic API key", "claude"),
            ("OpenAI with your OpenAI API key", "openai"),
        ]
        choices = [questionary.Choice(title, value=value, shortcut_key=str(index))
                   for index, (title, value) in enumerate(options, start=1)]
        return questionary.select(
            "Which AI should run it? Your code goes only to the one you pick.",
            choices=choices,
            qmark="",
            pointer="→",
            use_shortcuts=True,
        ).ask()

    def _choose_model(self, prompt, models):
        """Pick a model by name from (name, note) pairs; None if cancelled."""
        choices = [questionary.Choice(f"{name} ({note})", value=name, shortcut_key=str(i))
                   for i, (name, note) in enumerate(models, start=1)]
        return questionary.select(prompt, choices=choices, qmark="", pointer="→",
                                  use_shortcuts=True).ask()

    def _ensure_api_key(self, provider):
        """Make sure an API-key provider has a key, asking once and saving it.

        Agent CLIs carry their own sign-in, so they always pass. Returns False
        if the user gives no key.
        """
        from clausi.utils import config as config_module

        if provider == "claude":
            label, field, url, prefix = "Anthropic", "anthropic", "https://console.anthropic.com/settings/keys", "sk-ant-"
            existing = config_module.get_anthropic_key()
        elif provider == "openai":
            label, field, url, prefix = "OpenAI", "openai", "https://platform.openai.com/api-keys", "sk-"
            existing = config_module.get_openai_key()
        else:
            return True
        if existing:
            return True

        console.print(f"\n[yellow]{label} API key not found.[/yellow]")
        console.print("[dim]Opening your browser to create one...[/dim]\n")
        import webbrowser
        webbrowser.open(url)
        console.print("[cyan]1.[/cyan] Create a new API key in the browser")
        console.print(f"[cyan]2.[/cyan] Copy the key (starts with {prefix}...)")
        console.print("[cyan]3.[/cyan] Paste it below\n")

        api_key = Prompt.ask(f"[cyan]Paste your {label} API key[/cyan]")
        if not (api_key and api_key.strip()):
            console.print("[yellow]No API key provided.[/yellow]")
            return False
        config = config_module.load_config() or {}
        config.setdefault("api_keys", {})[field] = api_key.strip()
        if not config_module.save_config(config):
            console.print("[red]Failed to save API key[/red]\n")
            return False
        console.print(f"[green]{emoji('check')}[/green] API key saved to ~/.clausi/config.yml. "
                      "You won't need to enter it again.\n")
        return True

    def scan_wizard(self):
        """Interactive scan wizard with numbered steps."""
        console.print("\n[bold cyan]Scan Wizard[/bold cyan]\n")

        # Step 1: Directory selection with browser
        path = self.select_path()

        if path is None:
            console.print("\n[yellow]Scan cancelled[/yellow]\n")
            return

        if not os.path.exists(path):
            console.print(f"[red]Error: Path '{path}' does not exist[/red]\n")
            return

        console.print(f"[green]Selected:[/green] {Path(path).resolve()}")

        # Step 2: AI provider - always the user's own
        console.print()
        provider = self._choose_provider()
        if provider is None:
            console.print("\n[yellow]Scan cancelled[/yellow]\n")
            return

        provider_flag = f"--{provider}"
        if provider == "claude":
            model_name = self._choose_model("Select Claude model:", [
                ("claude-opus-5", "Recommended - most capable"),
                ("claude-sonnet-5", "Cheaper, still strong"),
                ("claude-haiku-4-5", "Fastest, cheapest"),
            ])
            if model_name is None:
                console.print("\n[yellow]Scan cancelled[/yellow]\n")
                return
            provider_flag = f"--claude {model_name}"
        elif provider == "openai":
            model_name = self._choose_model("Select OpenAI model:", [
                ("gpt-6.1-sol", "Recommended - best balance"),
                ("gpt-6-astra", "Most capable, most expensive"),
                ("gpt-6.1-terra", "Faster, cheaper"),
                ("gpt-6-luna", "Fastest, lowest cost"),
            ])
            if model_name is None:
                console.print("\n[yellow]Scan cancelled[/yellow]\n")
                return
            provider_flag = f"--openai {model_name}"

        if not self._ensure_api_key(provider):
            console.print("[yellow]Scan cancelled.[/yellow]\n")
            return

        # Step 3: Regulations - now with proper checkbox selection
        console.print()
        selected_regs = self.select_regulations(project_path=path)

        if selected_regs is None:
            console.print("\n[yellow]Scan cancelled[/yellow]\n")
            return

        # Build regulation flags
        reg_flags = " ".join([f"-r {r}" for r in selected_regs])

        # Step 4: scope. Only presets every selected regulation defines: a
        # custom regulation has none, and scan stops on a preset it lacks.
        from clausi.core import clause_selector
        offered = [
            ("critical-only", "Critical-only preset (faster, a triage pass)"),
            ("high-priority", "High-priority preset (a triage pass)"),
        ]
        offered = [(name, label) for name, label in offered
                   if all(clause_selector.get_preset_clauses(r, name) for r in selected_regs)]
        preset_flag = ""
        if offered:
            console.print()
            choices = [questionary.Choice("Full scan (all clauses)", value="", shortcut_key="1")]
            choices += [questionary.Choice(label, value=f"--preset {name}", shortcut_key=str(i))
                        for i, (name, label) in enumerate(offered, start=2)]
            preset_choice = questionary.select(
                "Scope:", choices=choices, qmark="", pointer="→", use_shortcuts=True
            ).ask()
            if preset_choice is None:
                console.print("\n[yellow]Scan cancelled[/yellow]\n")
                return
            preset_flag = preset_choice

        # Build and run command
        args = ["scan", path, *reg_flags.split()]
        if provider_flag:
            args += provider_flag.split()
        if preset_flag:
            args += preset_flag.split()
        args.append("--open-findings")

        console.print(f"\n[dim]Running: {show_command(args)}[/dim]\n", highlight=False)
        exit_code = run_clausi(args)

        abs_path = str(Path(path).resolve())
        self.last_scan_path = abs_path

        # 0 = complete (1 only with --fail-on, which the wizard never passes);
        # 2 = the scan did not complete - the reason is printed above.
        if exit_code == 0:
            reports = self.find_remediation_files(abs_path)
            if reports:
                console.print()
                if questionary.confirm("Open the report now?", default=True).ask():
                    self.view_remediation_guide(abs_path)
        elif exit_code == 2:
            console.print("\n[yellow]The scan did not complete; see the messages above. "
                          "Any reports written are partial.[/yellow]")

        console.print()

    def docs_wizard(self):
        """Interactive documentation generation wizard (runs on the user's own AI)."""
        console.print("\n[bold cyan]Documentation Generator[/bold cyan]\n")
        console.print("[dim]Generate AI-powered documentation for your project with your own AI.[/dim]\n")

        path = self.select_path()

        if path is None:
            console.print("\n[yellow]Cancelled[/yellow]\n")
            return

        if not os.path.exists(path):
            console.print(f"[red]Error: Path '{path}' does not exist[/red]\n")
            return

        console.print(f"[green]Selected:[/green] {Path(path).resolve()}")

        # AI provider - always the user's own
        console.print()
        provider = self._choose_provider()
        if provider is None or not self._ensure_api_key(provider):
            console.print("\n[yellow]Cancelled[/yellow]\n")
            return
        provider_flag = f"--{provider}"

        # Build and run command
        args = ["docs", "generate", path, provider_flag]
        console.print(f"\n[dim]Running: {show_command(args)}[/dim]\n", highlight=False)
        exit_code = run_clausi(args)

        if exit_code == 0:
            abs_path = Path(path).resolve()
            docs_dir = abs_path / "clausi" / "docs" / "latest"
            if docs_dir.exists():
                console.print(f"\n[green]{emoji('check')}[/green] Documentation generated in: {docs_dir}")

                open_docs = questionary.confirm(
                    "Open documentation in browser/editor?",
                    default=True
                ).ask()
                if open_docs:
                    index_file = docs_dir / "index.md"
                    if index_file.exists():
                        self.open_file(index_file)
                    else:
                        if sys.platform == 'win32':
                            os.startfile(str(docs_dir))
                        elif sys.platform == 'darwin':
                            subprocess.run(["open", str(docs_dir)])
                        else:
                            subprocess.run(["xdg-open", str(docs_dir)])

        console.print()


if __name__ == "__main__":
    app = ClausInteractiveTUI()
    app.run()
