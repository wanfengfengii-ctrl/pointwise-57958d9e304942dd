import argparse
import json
from tempfile import TemporaryDirectory
from urllib.request import urlopen

from rounds.http import post_json
from rounds.storage import ApiError
from serve_api import serving


def client(address):
    with urlopen(address + "/healthz", timeout=5) as response:
        assert json.load(response) == {"status": "ready"}

    def call(owner, route, **body):
        if owner != "duty":
            route = "/stations/" + owner + route
            body["station"] = owner
        return post_json(address, route, {"round": "REUSE", **body}, timeout=5)

    return call


def expect(result, status):
    assert result["status"] == status, result
    return result


def start(call, order, run, bed, limit, **options):
    expect(call("A", "/queue", order=order, bed=bed, limit=limit), "queued")
    return call("A", "/begin", order=order, op=run, **options)


def ordinary(call, number, liters):
    run, event, stop = "K" + number, "E" + number, "S" + number
    expect(start(call, "east-" + number, run, "east", liters), "opened")
    meter = expect(call("A", "/meter", run=run, op=event, liters=liters), "dispensed")
    expect(call("A", "/stop", run=run, op=stop), "stopped")
    return meter


def prefix(call):
    expect(call("duty", "/open", total=8, stations=["A", "B"], beds=["east", "west"]), "opened")
    expect(call("duty", "/grant", station="A", op="GA", liters=6), "complete")
    expect(call("duty", "/grant", station="B", op="GB", liters=2), "complete")
    meter = ordinary(call, "1", 2)
    allowance = call("A", "/allowance")
    assert allowance == {"net": 6, "dispensed": 2, "committed": 0, "available": 4}, allowance
    return {"meter": meter, "allowance": allowance}


def mixed(call):
    first = expect(call("A", "/reclaim", op="R1", meter_op="E1", liters=1), "reclaimed")
    opened = expect(start(call, "west-mix", "KM", "west", 3, reuse=True), "opened")
    ordinary(call, "2", 1)
    second = expect(call("A", "/reclaim", op="R2", meter_op="E2", liters=1), "reclaimed")
    assert call("A", "/reclaim", op="R2", meter_op="E2", liters=1) == second
    try:
        call("A", "/reclaim", op="another", meter_op="E2", liters=1)
    except ApiError as error:
        assert error.status == 409, error
    else:
        raise AssertionError("E2 was registered twice")

    policy = opened["policy"]
    fresh_first, uses, available, reclaimed_available, ordinary_status, transfer_status = {
        "fixed": (1, {"R1": 1}, 1, 1, "denied", "denied"),
        "per_meter": (0, {"R1": 1, "R2": 1}, 2, 0, "opened", "complete"),
    }[policy]
    meter = expect(call("A", "/meter", run="KM", op="M1", liters=2), "dispensed")
    assert (meter["fresh"], meter["remaining"]) == (fresh_first, 1), meter
    actual_uses = {use["reclaim_op"]: use["liters"] for use in meter["reclaim_uses"]}
    assert actual_uses == uses and len(meter["reclaim_uses"]) == len(uses), meter
    allowance = call("A", "/allowance")
    assert (allowance["available"], allowance["reclaimed_available"]) == (available, reclaimed_available), allowance
    expect(start(call, "probe", "KP", "west", 2), ordinary_status)
    if ordinary_status == "opened":
        expect(call("A", "/stop", run="KP", op="SP"), "stopped")
    transfer = expect(call("duty", "/transfer", source="A", target="B", op="T", liters=2), transfer_status)
    last = expect(call("A", "/meter", run="KM", op="M2", liters=1), "dispensed")
    assert (last["fresh"], last["reclaim_uses"], last["remaining"]) == (1, [], 0), last
    expect(call("A", "/stop", run="KM", op="SM"), "stopped")

    record = expect(call("duty", "/closeout", op="H"), "sealed")
    fresh = 4 + fresh_first
    assert (record["policy"], record["dispensed"], record["fresh"], record["reclaimed"], record["unused"]) == (
        policy, 6, fresh, 6 - fresh, 8 - fresh
    ), record
    station = next(item for item in record["stations"] if item["station"] == "A")
    assert {item["op"]: item for item in station["reclaims"]} == {"R1": first, "R2": second}, station
    run = next(item for item in station["runs"] if item["run"] == "KM")
    assert run["events"] == [meter, last], run
    return {"meter": meter, "transfer": transfer, "archive": record}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("case", choices=("prefix", "mixed"))
    args = parser.parse_args()
    with TemporaryDirectory(prefix="greenhouse-reclaim-") as directory:
        with serving(directory, 0) as address:
            call = client(address)
            result = prefix(call)
            if args.case == "mixed":
                result = mixed(call)
        if args.case == "mixed":
            with serving(directory, 0) as address:
                call = client(address)
                assert call("duty", "/archive", op="H") == result["archive"]
                assert call("A", "/meter", run="KM", op="M1", liters=2) == result["meter"]
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
