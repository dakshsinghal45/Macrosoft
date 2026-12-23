"""Run log: every progress line goes to the console AND to a log file.

The console is lost when the process is killed on stage; the file is not.
Judges review logs at screening, so each line is timestamped and tagged with
the process id (a restart shows up as a new pid).

File: config.toml [paths].log_file (default data/logs/run.log). Appends only.
"""
import os
import time


def make_logger(cfg, echo=print):
    path = cfg["paths"].get("log_file", "data/logs/run.log")
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    pid = os.getpid()

    def log(*parts):
        line = " ".join(str(x) for x in parts)
        echo(line)
        stamp = time.strftime("%Y-%m-%dT%H:%M:%S%z")
        with open(path, "a", encoding="utf-8") as f:   # opened per line, so a kill never loses a buffered line
            f.write(f"{stamp} pid={pid} {line}\n")

    log.path = path
    return log
