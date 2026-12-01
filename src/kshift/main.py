#!/usr/bin/env python

import click

from datetime import datetime, timedelta
from os import system, makedirs, getenv
import subprocess
from shutil import which

import logging
from logging.handlers import RotatingFileHandler
import json

from importlib.resources import files
from pathlib import Path

from kshift.conf import load_config

from string import Template

from kshift.theme import *

c = load_config()

###################################
# Logging
###################################

log_file = c.xdg_cache / "kshift" / "kshift.log"
cache_dir = log_file.parent
cache_dir.mkdir(parents=True, exist_ok=True)

# Setup RotatingFileHandler for the same file
handler = RotatingFileHandler(log_file,
                              maxBytes=1 * 1024 * 1024,
                              backupCount=1)
formatter = logging.Formatter("%(asctime)s - %(levelname)s - %(message)s",
                              datefmt="%Y-%m-%d %H:%M:%S")
handler.setFormatter(formatter)

# Configure logging
logging.basicConfig(level=logging.INFO, handlers=[handler])


def log_theme_change(theme_name):
    """
    Log a theme change event with structured data.
    """
    log_data = {
        "event": "theme_change",
        "theme": theme_name,
        "source": getenv("SOURCE", "direct")
    }
    logging.info(json.dumps(log_data))  # Use JSON for structured logs


def log_element_change(theme: Theme):
    log_data = {"event": "specific_change", "theme": str(theme)}
    logging.info(json.dumps(log_data))


def log_timer_write(themes):
    log_data = {"event": "timers_written", "themes": themes}
    logging.info(json.dumps(log_data))


def _parse_log_file(path):
    """Return the last systemd theme change in one log file, or None."""
    if not path.exists():
        return None

    with open(path, "r") as f:
        for line in reversed(f.readlines()):
            try:
                # Extract JSON from log message
                timestamp, _, json_data = line.partition("- INFO - ")
                log_entry = json.loads(json_data)

                # Check if this log entry is a theme change event
                if log_entry.get("event") == "theme_change" and log_entry.get(
                        "source") == "systemd" and c.themes.get(
                            log_entry.get("theme")):

                    log_time = datetime.fromisoformat(timestamp.strip())
                    return (log_entry["theme"], log_time)

            except (json.JSONDecodeError, ValueError):
                # Skip lines that aren't properly formatted
                continue

    return None


def parse_theme_logs(log_file):
    """Parse the last systemd theme change, including the rotated backup.

    The rotating handler keeps one backup, so an event written shortly before
    a rotation lives in ``<log>.1``. The current file always wins; the backup
    is only consulted when it has no matching entry.
    """
    log_file = Path(log_file)
    backup = log_file.parent / f"{log_file.name}.1"

    for path in (log_file, backup):
        parsed = _parse_log_file(path)
        if parsed is not None:
            return parsed

    return None


def _select_current_theme(themes, reference_time=None, last_log_theme=None):
    """Return the theme whose most recent daily activation has occurred.

    Occurrences are compared as wall-clock minutes in local time. A DST
    transition therefore does not shift the decision: after a spring-forward
    jump a 02:30 schedule counts as past at 03:00 even though it did not occur
    that day, and the repeated fall-back hour is treated as one wall-clock
    hour.
    """
    now = reference_time or datetime.now()
    now_minute = now.replace(second=0, microsecond=0)
    candidates = []

    # Theme timer events recur daily. Compare their wall-clock minute, rather
    # than the date used when the config was loaded or solar seconds that
    # systemd's HH:MM OnCalendar trigger cannot represent.
    for name, config in themes.items():
        for scheduled_time in config.time:
            if not isinstance(scheduled_time, datetime):
                continue
            for day_offset in (0, 1):
                event_date = now.date() - timedelta(days=day_offset)
                event_time = datetime.combine(event_date,
                                              scheduled_time.time())
                event_time = event_time.replace(second=0, microsecond=0)
                if event_time <= now_minute:
                    candidates.append((event_time, 0, name))

    if last_log_theme:
        name, log_time = last_log_theme
        log_time = log_time.replace(second=0, microsecond=0)
        if log_time <= now_minute:
            candidates.append((log_time, 1, name))

    if not candidates:
        return None

    return max(candidates)[2]


def _daily_schedules(themes):
    """True when every timed theme uses a daily datetime schedule.

    The catch-up selector compares wall-clock minutes, which only works for
    datetime events (HH:MM or solar). Calendar expressions (weekly, monthdays,
    ...) cannot be compared that way, so those configs keep the named systemd
    activations instead.
    """
    return all(
        not conf.time or all(isinstance(t, datetime) for t in conf.time)
        for conf in themes.values())


###################################
# systemd
###################################


# Writes the timers/services for each timed theme
def write_systemd():

    def write_timer(path, subs):
        # write theme timer
        with open(path, "w") as file:
            template = Template(
                open(c.config_loc_base / "templates/template.timer").read())

            file.write(template.substitute(subs))

    def write_service(path, subs):
        # write theme timer
        with open(path, "w") as file:
            template = Template(
                open(c.config_loc_base / "templates/template.service").read())

            file.write(template.substitute(subs))

    kshift_path = which("kshift") or "kshift"
    written_timers = []
    units_changed = False
    removed_timer = False
    automatic_schedule = _daily_schedules(c.themes)

    # Remove any old timers
    for name, conf in c.themes.items():
        timer = c.systemd_loc / f"kshift-{name}.timer"
        if not conf.time and timer.exists():
            timer.unlink()
            removed_timer = True

    # Write services for each theme
    # Write timer if they have 'time' option
    for (name, conf) in c.themes.items():

        # Convert any datetime objects to simple HH:MM
        # Datetime objects were originally in HH:MM or sunset/sunrise
        # If it is a string, it was a verified OnCalendar time
        theme_times = []
        for t in conf.time:
            if isinstance(t, datetime):
                t = datetime.strftime(t, "%H:%M")

            theme_times.append(t)

        timer_path = (c.systemd_loc / f"kshift-{name}.timer")

        calendar_times = ""
        for t in theme_times:
            calendar_times += f'OnCalendar={t}\n'

        # Cannot have timer with no timer action
        if calendar_times:
            # No cross-theme ordering: a timer already runs before the
            # service it activates, and the catch-up recheck makes ordering
            # peers unnecessary. An After= line here forms an ordering cycle
            # (systemd-analyze verify reports it).
            timer_content = Template(
                open(c.config_loc_base / "templates/template.timer").read()
            ).substitute({
                "description": f'kshift timer for theme {name}',
                # Keep the key for templates installed by older
                # releases; substituting an empty value removes the
                # stale After= line from those units.
                "unit_options": "",
                "timer_action": f'{calendar_times}\nPersistent=true'
            })
            # Compare rendered content, not just OnCalendar lines, so an
            # existing install is rewritten when the template changes.
            if not timer_path.exists() or timer_path.read_text(
            ) != timer_content:
                timer_path.write_text(timer_content)
                written_timers.append(name)
                units_changed = True

        service_path = c.systemd_loc / f"kshift-{name}.service"
        service_theme = (""
                         if automatic_schedule and conf.time else f" {name}")
        service_content = Template(
            open(c.config_loc_base /
                 "templates/template.service").read()).substitute({
                     "description":
                     f"kshift service for theme {name}",
                     "command":
                     f"{kshift_path} theme{service_theme}",
                 })
        if not service_path.exists() or service_path.read_text(
        ) != service_content:
            service_path.write_text(service_content)
            units_changed = True

    # write startup timer & service
    startup_timer = c.systemd_loc / "kshift-startup.timer"
    startup_service = c.systemd_loc / "kshift-startup.service"
    if not startup_timer.exists() or not startup_service.exists():

        subs = {
            "description": 'kshift startup timer',
            "unit_options": "",
            "timer_action": 'OnStartupSec=5'
        }
        write_timer(startup_timer, subs)
        written_timers.append("startup")

        subs = {
            "description": 'kshift startup service',
            "command": f"{kshift_path}"
        }
        write_service(startup_service, subs)

    if units_changed or written_timers or removed_timer:
        system("systemctl --user daemon-reload")

    if len(written_timers) > 0:
        log_timer_write(written_timers)

        timers_str = ""
        for t in written_timers:
            timers_str += f"kshift-{t}.timer "

        system(f"systemctl --user enable { timers_str }")
        system(f"systemctl --user start { timers_str }")


###################################
# CLI
###################################


@click.group(
    invoke_without_command=True,
    help="KDE Theme Switching (kshift)",
)
@click.pass_context
def cli(ctx):
    """Main entry point for the kshift CLI."""
    if ctx.invoked_subcommand is None:
        # Call the theme subcommand if no subcommand is provided
        ctx.invoke(theme)


# Installs systemd services and timers
@cli.command(help="Install kshift systemd services")
def install():

    answer = input("Are you sure you want to install kshift? [y/n]: ")
    if answer in ("Y", "y", "yes"):

        if not c.config_loc_base.exists():
            c.config_loc_base.mkdir()

        if not (c.config_loc_base / "templates").exists():
            system(
                f'cp -r {files("kshift") / "templates"} {c.config_loc_base}')

        if not c.config_loc.exists():
            system(
                f"cp {files('kshift') / 'defaults.yml'} {c.config_loc_base / 'kshift.yml'}"
            )

        makedirs(c.systemd_loc, exist_ok=True)

        print("Writing & enabling theme timers and services...")
        write_systemd()


# Removes kshift timer
@cli.command(help="Remove kshift systemd services")
def remove():

    answer = input("Are you sure you want to remove kshift? [y/n]: ")
    if answer in ("Y", "y", "yes"):
        print("Removing kshift timers and services...")

        system(f"rm {c.systemd_loc / 'kshift-'}*")

        system("systemctl --user daemon-reload")


@cli.command(help="Display kshift status")
def status():
    c.status()


@cli.command(help="Edit the kshift configuration file")
def config():
    """Edit the configuration file."""

    filepath = c.config_loc
    if filepath.exists():
        try:
            # Use xdg-open to open the file in the default editor
            subprocess.run(["xdg-open", filepath], check=True)
            print(f"Opened {filepath} in the default editor.")
        except subprocess.CalledProcessError as e:
            print(f"Failed to open the file: {e}")
    else:
        print(f"Config does not exist @ {filepath}")


@cli.command(help="Tail on kshift logs")
@click.option(
    "-a",
    "--all",
    is_flag=True,
    help="Print the entire log file",
)
def logs(all):

    print(f"Log @ {log_file}")
    with open(log_file, 'r') as f:
        lines = f.readlines()
        if not all:
            lines = lines[-10:]

        for line in lines:
            print(line, end="")


@cli.command(help="List possible themes or attributes")
@click.argument("attribute",
                type=click.Choice([
                    "themes", "colorschemes", "cursorthemes", "desktopthemes",
                    "iconthemes", "wallpapers"
                ],
                                  case_sensitive=False))
def list(attribute):

    def print_available(attr, items):
        print(f"Available {attr}:")
        for a in items:
            print(f"- {a}")

    if attribute == "themes":
        for name, conf in c.themes.items():
            print(f"theme: {name}\n    {conf}\n")
            pass

    items = []
    match attribute:
    # items are the class.available
        case "colorschemes":
            items = Colorscheme.fetch_colorschemes()[0]
        case "cursorthemes":
            items = CursorTheme.fetch_cursorthemes()[0]
        case "desktopthemes":
            items = DesktopTheme.fetch_desktopthemes()[0]
        case "iconthemes":
            items = IconTheme.fetch_iconthemes()[0]
        case "wallpapers":
            items = Wallpaper.fetch_wallpapers()[0]

    if items:
        print_available(attribute, items)


@cli.command(help="Change themes or apply specific theme elements")
@click.argument("theme",
                type=str,
                required=False,
                default=None,
                nargs=1,
                metavar="[THEME_NAME]")
@click.option(
    "-csr",
    "--cursortheme",
    type=str,
    help="Set a specific cursor theme (overrides theme)",
)
@click.option(
    "-c",
    "--colorscheme",
    type=str,
    help="Set a specific colorscheme (overrides theme)",
)
@click.option(
    "-dk",
    "--desktop_theme",
    type=str,
    help="Set a specific desktop theme (overrides theme)",
)
@click.option(
    "-i",
    "--icontheme",
    type=str,
    help="Set a specific icon theme (overrides theme)",
)
@click.option(
    "-w",
    "--wallpaper",
    type=str,
    help="Set a specific wallpaper (overrides theme)",
)
def theme(theme, colorscheme, cursortheme, desktop_theme, icontheme,
          wallpaper):

    kshift_status = subprocess.run(
        "systemctl --user is-enabled kshift-startup.timer".split(),
        stdout=subprocess.PIPE).stdout.decode('utf-8').strip()

    # Older installed units pass their fixed theme as an argument. When that
    # theme uses daily HH:MM or solar schedules, re-evaluate the current state
    # so simultaneous Persistent timers cannot apply stale arguments in turn.
    last_log_theme = None
    automatic_schedule = _daily_schedules(c.themes)
    if (theme and getenv("SOURCE") == "systemd" and theme in c.themes
            and c.themes[theme].time and automatic_schedule):
        # Older installed units pass a fixed theme argument. Re-evaluate it
        # when every timed theme uses daily datetime events, which this selector
        # can compare reliably across a Persistent timer catch-up.
        theme = None

    if theme:
        if theme in c.themes:
            print(f"Applying theme {theme}...")
            c.themes[theme].kshift()
            log_theme_change(theme)
        else:
            print(f"Error: Theme '{theme}' not found in configuration.")

    if any([colorscheme, cursortheme, desktop_theme, icontheme, wallpaper]):
        # Apply individual theme elements dynamically
        custom_theme = Theme(
            colorscheme=colorscheme,
            cursortheme=cursortheme,
            icontheme=icontheme,
            wallpaper=wallpaper,
            desktoptheme=desktop_theme,
        )
        print("Applying custom theme elements...")
        custom_theme.kshift()
        log_element_change(custom_theme)

    # If there were no arguments
    # Determine which theme should be active, then shift to it
    if not any([theme, colorscheme, icontheme, wallpaper, desktop_theme]):

        if kshift_status == "enabled":
            last_log_theme = parse_theme_logs(log_file)

        curr_theme = _select_current_theme(c.themes,
                                           last_log_theme=last_log_theme)
        if curr_theme:
            print(f"Applying theme {curr_theme}...")

            c.themes[curr_theme].kshift()
            log_theme_change(curr_theme)

    # Update systemd if installed
    if kshift_status == "enabled":
        write_systemd()


if __name__ == "__main__":
    cli()
