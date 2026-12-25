"""Read stream metadata in a separate worker, with no network protocols."""
import json
import sys

import av


def inspect(fmt, path):
    with av.open(path, format=fmt, options={"protocol_whitelist": "file"}) as container:
        meta = {}
        if container.duration is not None:
            meta["duration"] = container.duration / av.time_base
        if container.start_time is not None:
            meta["start_time"] = container.start_time / av.time_base
        if "duration" not in meta:
            raise ValueError("missing duration")
        streams = []
        for stream in container.streams:
            if stream.type not in ("audio", "video"):
                continue
            item = {"codec_type": stream.type}
            if stream.type == "video":
                item.update(width=stream.width, height=stream.height,
                            disposition={"attached_pic": bool(stream.disposition & av.stream.Disposition.attached_pic)})
            for attr in ("duration", "start_time"):
                value = getattr(stream, attr)
                if value is not None:
                    item[attr] = float(value * stream.time_base)
            streams.append(item)
        return {"format": meta, "streams": streams}


if __name__ == "__main__":
    print(json.dumps(inspect(*sys.argv[1:])))
