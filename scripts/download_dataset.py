import argparse
import shutil
import tempfile
from pathlib import Path
from urllib.request import urlopen

from app.config import settings
from scripts.dataset import SHA256, URL, read_archive


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Download or validate the official Twiggy dataset."
    )
    parser.add_argument("--archive", type=Path, help="Use an existing copy of the official ZIP.")
    args = parser.parse_args()
    target = settings().dataset_file
    target.parent.mkdir(parents=True, exist_ok=True)
    if not target.exists() or args.archive:
        with tempfile.TemporaryDirectory(dir=target.parent) as temp:
            candidate = Path(temp) / "candidate.zip"
            if args.archive:
                shutil.copyfile(args.archive, candidate)
            else:
                with urlopen(URL, timeout=30) as response, candidate.open("wb") as output:
                    content = response.read(8_000_001)
                    if len(content) > 8_000_000:
                        raise ValueError("Download exceeds size limit.")
                    output.write(content)
            read_archive(candidate)
            candidate.replace(target)
    restaurants, dishes, intents = read_archive(target)
    print(f"SHA-256 {SHA256}")
    print(
        f"Validated {len(restaurants)} restaurants, {len(dishes)} dishes, {len(intents)} intents."
    )


if __name__ == "__main__":
    main()
