"""Group per-object detection lines (perception.py writes one JSON line per object)
back into whole frames, so core_intelligence sees every object of a frame in one
process_frame call. Without this the collision gate can never see both objects of a
pair in the same frame and never confirms a crash.

A frame is complete when a line with a different frame_id arrives, or when the
caller flushes (end of file / no new lines for a while)."""


class FrameGrouper:
    def __init__(self):
        self._frame_id = None
        self._records = []

    def add(self, record):
        """Add one detection line. Returns the previous frame's records when this line
        starts a new frame, else None."""
        fid = record.get("frame_id")
        done = None
        if self._records and fid != self._frame_id:
            done = self._records
            self._records = []
        self._frame_id = fid
        self._records.append(record)
        return done

    def flush(self):
        """Return the buffered (last) frame, if any, and clear the buffer."""
        done, self._records = self._records, []
        return done or None


def frame_inputs(records):
    """(detections, bbox_lookup, timestamp) for one frame's records."""
    bbox_lookup = {r["object_id"]: r["bbox"] for r in records}
    return records, bbox_lookup, records[0]["timestamp"]
