"""Run lectures without the window: python -m app.cli <subject> <file> [<file> ...]"""
import sys
import time

from .pipeline import Manager


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    subject, files = sys.argv[1], sys.argv[2:]
    manager = Manager(on_log=print)
    jobs = []
    for path in files:
        job, reason = manager.add(path, subject)
        if job:
            jobs.append(job)
        else:
            print(reason)
    while manager.any_active():
        time.sleep(1)
    for job in jobs:
        print(job.name, job.status, job.steps, job.message, job.url, job.warnings)
    sys.exit(0 if all(j.status in ("done", "silent") for j in jobs) else 1)


if __name__ == "__main__":
    main()
