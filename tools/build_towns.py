"""Makes backend/towns.npz, the towns that SortaPix knows, from three files of
https://download.geonames.org/export/dump/ (CC BY 4.0):

    python tools/build_towns.py cities500.zip admin1CodesASCII.txt countryInfo.txt
"""
import sys
import zipfile
from pathlib import Path

import numpy as np

# Districts of a city, and what is no longer there.
LEFT_OUT = {"PPLX", "PPLH", "PPLQ", "PPLW", "PPLCH"}


def text_of(names):
    return np.frombuffer("\n".join(names).encode("utf-8"), np.uint8)


def main(cities, regions, countries, target):
    region_names = {code: name for code, name, *_ in
                    (line.split("\t") for line in Path(regions).read_text(encoding="utf-8").splitlines())}
    country_names = {fields[0]: fields[4] for fields in
                     (line.split("\t") for line in Path(countries).read_text(encoding="utf-8").splitlines()
                      if line and not line.startswith("#"))}
    with zipfile.ZipFile(cities) as archive:
        rows = [line.split("\t") for line in archive.read("cities500.txt").decode("utf-8").splitlines()]
    rows = sorted((row for row in rows if row[7] not in LEFT_OUT), key=lambda row: float(row[4]))
    where = [(region_names.get(f"{row[8]}.{row[10]}", ""), country_names.get(row[8], "")) for row in rows]
    areas = sorted(set(where))
    number = {area: i for i, area in enumerate(areas)}
    np.savez_compressed(
        target,
        id=np.array([int(row[0]) for row in rows], np.int32),
        lat=np.array([float(row[4]) for row in rows], np.float32),
        lng=np.array([float(row[5]) for row in rows], np.float32),
        people=np.array([int(row[14] or 0) for row in rows], np.int32),
        area=np.array([number[area] for area in where], np.int32),
        names=text_of([row[1] for row in rows]),
        areas=text_of(["\t".join(area) for area in areas]))
    print(f"{len(rows)} towns in {target}")


if __name__ == "__main__":
    main(*sys.argv[1:4], Path(__file__).resolve().parent.parent / "backend/towns.npz")
