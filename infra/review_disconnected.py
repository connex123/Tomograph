"""Stage pinned OCI bytes, then run both recoveries, inspections and grades under one egress block."""
if __package__:
    from . import review_pipeline as pipeline, review_registry as mirror
else:
    import review_pipeline as pipeline
    import review_registry as mirror

grade = pipeline.grade
guard = grade.guard
live = grade.live


def run(root, lock, device, address, seed):
    with mirror.registry() as served:
        with guard.isolated(device) as drops:
            before = drops()
            guard.probe(address, True)
            live.require(drops() > before, "no measured drops before capture")
            job, result = pipeline.run(root, lock, device, address, seed, outer_guard=drops)
            live.require(served == {"busybox", "python"}, "missing local image imports")
            live.require(not any(live.inventory(live.cli_env()).values()), "lab not empty")
            previous = drops()
            guard.probe(address, True)
            final = drops()
            live.require(final > previous >= result["blocked_packets"], "invalid isolation counters")
    guard.probe(address, False)
    result.update(schema="tomo.disconnected.v1", local_manifests=sorted(served), blocked_packets=final)
    live.require(live.publish(job, "pipeline.json", live._encode(result)), "duplicate pipeline result")
    return result


if __name__ == "__main__":
    grade.main(run, __doc__)
