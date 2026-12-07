#!/usr/bin/env python3
"""Проверяет исходники на случайно вставленные служебные строки инструментов."""
from __future__ import annotations

import argparse
import re
import subprocess
import sys
from pathlib import Path

# Проверяем только файлы, в которых может находиться исполняемый код или конфигурация.
SOURCE_SUFFIXES = {
    ".py", ".pyi", ".js", ".jsx", ".mjs", ".cjs", ".ts", ".tsx",
    ".html", ".htm", ".asp", ".aspx", ".inc", ".php", ".css", ".scss",
    ".sql", ".sh", ".bash", ".ps1", ".bat", ".cmd", ".yml", ".yaml",
    ".toml", ".ini", ".cfg", ".conf", ".xml", ".json", ".go", ".rs",
    ".java", ".cs", ".vb", ".vbs",
}

# Исключаем каталоги зависимостей и артефакты сборки.
EXCLUDED_PARTS = {
    ".git", ".venv", "venv", "node_modules", "__pycache__", "dist", "build",
    "coverage", "vendor", "third_party", "third-party", "site-packages",
}

# Используем только специфичные маркеры, чтобы не создавать ложные срабатывания.
ARTIFACT_PATTERNS = [
    (
        "служебная строка RDC executed on device",
        re.compile(r"\[?executed\s+on\s+device\s*:\s*[A-Za-z0-9_.-]+", re.IGNORECASE),
    ),
    (
        "служебная строка о загруженном Gizmo-файле",
        re.compile(
            r"Gizmo\s+uploaded\s+file\s+with\s+ID\s+['\"]?file_[0-9a-f]{8,}",
            re.IGNORECASE,
        ),
    ),
    (
        "служебная пометка недоступности файла",
        re.compile(
            r"This\s+file\s+is\s+NOT\s+accessible\s+with\s+the\s+myfiles_browser\s+tool",
            re.IGNORECASE,
        ),
    ),
]


def git_file_list(staged: bool) -> list[Path]:
    """Получает список отслеживаемых или подготовленных к коммиту файлов."""
    command = (
        ["git", "diff", "--cached", "--name-only", "--diff-filter=ACMR"]
        if staged
        else ["git", "ls-files"]
    )
    try:
        result = subprocess.run(
            command, check=True, capture_output=True, text=True, encoding="utf-8"
        )
    except (subprocess.CalledProcessError, FileNotFoundError) as exc:
        print(f"Не удалось получить список файлов Git: {exc}", file=sys.stderr)
        raise SystemExit(2)
    return [Path(line) for line in result.stdout.splitlines() if line.strip()]


def should_scan(path: Path) -> bool:
    """Отбирает исходники и конфигурацию, исключая документацию и бинарные данные."""
    if path.suffix.lower() not in SOURCE_SUFFIXES:
        return False
    return not any(part in EXCLUDED_PARTS for part in path.parts)


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Поиск случайно вставленных служебных строк в исходниках."
    )
    parser.add_argument(
        "--staged",
        action="store_true",
        help="Проверить только файлы, подготовленные к коммиту.",
    )
    args = parser.parse_args()

    files = [path for path in git_file_list(args.staged) if should_scan(path)]
    findings: list[tuple[Path, int, str, str]] = []

    for path in files:
        # В staged-режиме проверяем именно индекс Git, а не рабочую копию файла.
        if args.staged:
            read = subprocess.run(
                ["git", "show", f":{path.as_posix()}"], capture_output=True
            )
            if read.returncode != 0:
                continue
            raw = read.stdout
        else:
            try:
                raw = path.read_bytes()
            except OSError as exc:
                print(
                    f"Предупреждение: не удалось прочитать {path}: {exc}",
                    file=sys.stderr,
                )
                continue

        # Бинарные файлы пропускаем; текст читаем с заменой некорректных байтов.
        if b"\x00" in raw[:8192]:
            continue
        content = raw.decode("utf-8-sig", errors="replace")
        for line_number, line in enumerate(content.splitlines(), start=1):
            for description, pattern in ARTIFACT_PATTERNS:
                if pattern.search(line):
                    findings.append(
                        (path, line_number, description, line.strip()[:240])
                    )

    if findings:
        print("Обнаружены возможные служебные строки в исходном коде:\n")
        for path, line_number, description, excerpt in findings:
            print(f"  {path}:{line_number}: {description}\n    {excerpt}")
        print(
            f"\nПроверено файлов: {len(files)}. "
            f"Найдено совпадений: {len(findings)}."
        )
        return 1

    print(
        f"Проверка чистоты исходников пройдена. Проверено файлов: {len(files)}."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
