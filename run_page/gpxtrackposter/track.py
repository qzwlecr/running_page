"""Create and maintain info about a given activity track (corresponding to one GPX file)."""

# Copyright 2016-2019 Florian Pigorsch & Contributors. All rights reserved.
# 2019-now yihong0618 Florian Pigorsch & Contributors. All rights reserved.
# Use of this source code is governed by a MIT-style
# license that can be found in the LICENSE file.

import datetime
import math
import os
from bisect import bisect_left, bisect_right
from collections import namedtuple
from datetime import timezone

import gpxpy as mod_gpxpy
import lxml
import polyline
import s2sphere as s2
from garmin_fit_sdk import Decoder, Stream
from garmin_fit_sdk.util import FIT_EPOCH_S
from polyline_processor import filter_out
from rich import print
from tcxreader.tcxreader import TCXReader

from .exceptions import TrackLoadError
from .utils import get_normalized_sport_type, parse_datetime_to_local

start_point = namedtuple("start_point", "lat lon")
run_map = namedtuple("polyline", "summary_polyline")

IGNORE_BEFORE_SAVING = os.getenv(
    "IGNORE_BEFORE_SAVING",
    False,  # noqa: PLW1508
)

# Garmin stores all latitude and longitude values as 32-bit integer values.
# This unit is called semicircle.
# So that gives 2^32 possible values.
# And to represent values up to 360° (or -180° to 180°), each 'degree' represents 2^32 / 360 = 11930465.
# So dividing latitude and longitude (int32) value by 11930465 will give the decimal value.
SEMICIRCLE = 11930465

BEST_EFFORT_DISTANCES = {
    "best_400m_time": 400,
    "best_800m_time": 800,
    "best_1k_time": 1000,
    "best_1600m_time": 1600,
    "best_2k_time": 2000,
    "best_5k_time": 5000,
    "best_10k_time": 10000,
    "best_half_marathon_time": 21097.5,
}

INDOOR_RUNNING_SUBTYPES = {
    "indoor",
    "indoorrunning",
    "treadmill",
    "virtualrun",
}


def is_indoor_running_subtype(subtype):
    """Return whether an activity subtype represents an indoor run."""

    normalized = str(subtype or "").lower()
    normalized = normalized.replace("_", "").replace("-", "").replace(" ", "")
    return normalized in INDOOR_RUNNING_SUBTYPES


def calculate_fastest_distance_time(records, target_distance):
    """Estimate the fastest time for a distance from FIT record samples.

    FIT records contain cumulative distance and timestamps.  The exact time at
    the target-distance boundary is linearly interpolated between samples.  We
    evaluate intervals anchored at both their start and end samples so a pace
    change at either boundary is considered.
    """

    segments = []
    segment = []
    previous_distance = None
    previous_timestamp = None

    for record in records:
        distance = record.get("distance")
        timestamp = record.get("timestamp")
        if not isinstance(distance, (int, float)) or not isinstance(
            timestamp, (int, float)
        ):
            continue
        if not math.isfinite(distance) or not math.isfinite(timestamp):
            continue

        distance = float(distance)
        timestamp = float(timestamp)
        if previous_timestamp is not None and (
            timestamp <= previous_timestamp or distance < previous_distance
        ):
            if segment:
                segments.append(segment)
            segment = []

        segment.append((distance, timestamp))
        previous_distance = distance
        previous_timestamp = timestamp

    if segment:
        segments.append(segment)

    best_time = None
    for points in segments:
        if len(points) < 2 or points[-1][0] - points[0][0] < target_distance:
            continue

        distances = [point[0] for point in points]

        # Anchor the start at every sample and interpolate the end boundary.
        for start_index, (start_distance, start_time) in enumerate(points):
            end_distance = start_distance + target_distance
            end_index = bisect_left(distances, end_distance, start_index + 1)
            if end_index >= len(points):
                break
            end_time = _interpolate_fit_timestamp(
                points, distances, end_index, end_distance
            )
            duration = end_time - start_time
            if duration > 0 and (best_time is None or duration < best_time):
                best_time = duration

        # Anchor the end at every sample and interpolate the start boundary.
        for end_index, (end_distance, end_time) in enumerate(points):
            start_distance = end_distance - target_distance
            if start_distance < distances[0]:
                continue
            start_index = bisect_right(distances, start_distance, 0, end_index) - 1
            if start_index < 0:
                continue
            if distances[start_index] == start_distance:
                start_time = points[start_index][1]
            else:
                start_time = _interpolate_fit_timestamp(
                    points, distances, start_index + 1, start_distance
                )
            duration = end_time - start_time
            if duration > 0 and (best_time is None or duration < best_time):
                best_time = duration

    return best_time


def _interpolate_fit_timestamp(points, distances, upper_index, target_distance):
    """Interpolate a timestamp at target_distance within adjacent FIT records."""

    upper_distance, upper_time = points[upper_index]
    if upper_distance == target_distance:
        return upper_time

    lower_distance, lower_time = points[upper_index - 1]
    distance_delta = upper_distance - lower_distance
    if distance_delta <= 0:
        return upper_time
    fraction = (target_distance - lower_distance) / distance_delta
    return lower_time + (upper_time - lower_time) * fraction


class Track:
    def __init__(self):
        self.file_names = []
        self.polylines = []
        self.polyline_str = ""
        self.track_name = None
        self.start_time = None
        self.end_time = None
        self.start_time_local = None
        self.end_time_local = None
        self.length = 0
        self.special = False
        self.average_heartrate = None
        self.elevation_gain = None
        self.moving_dict = {}
        self.run_id = 0
        self.start_latlng = []
        self.type = "Run"
        self.subtype = None  # for fit file
        self.device = ""
        for field in BEST_EFFORT_DISTANCES:
            setattr(self, field, None)

    def load_gpx(self, file_name):
        """
        TODO refactor with load_tcx to one function
        """
        try:
            self.file_names = [os.path.basename(file_name)]
            # Handle empty gpx files
            # (for example, treadmill runs pulled via garmin-connect-export)
            if os.path.getsize(file_name) == 0:
                raise TrackLoadError("Empty GPX file")
            with open(file_name, "r", encoding="utf-8", errors="ignore") as file:
                self._load_gpx_data(mod_gpxpy.parse(file))
        except Exception as e:  # noqa: BLE001
            print(
                f"Something went wrong when loading GPX. for file {self.file_names[0]}, we just ignore this file and continue"
            )
            print(str(e))

    def load_tcx(self, file_name):
        try:
            self.file_names = [os.path.basename(file_name)]
            # Handle empty tcx files
            # (for example, treadmill runs pulled via garmin-connect-export)
            tcx = TCXReader()
            if os.path.getsize(file_name) == 0:
                raise TrackLoadError("Empty TCX file")
            self._load_tcx_data(tcx.read(file_name), file_name=file_name)
        except Exception as e:  # noqa: BLE001
            print(
                f"Something went wrong when loading TCX. for file {self.file_names[0]}, we just ignore this file and continue"
            )
            print(str(e))

    def load_fit(self, file_name):
        try:
            self.file_names = [os.path.basename(file_name)]
            # Handle empty fit files
            # (for example, treadmill runs pulled via garmin-connect-export)
            if os.path.getsize(file_name) == 0:
                raise TrackLoadError("Empty FIT file")
            stream = Stream.from_file(file_name)
            decoder = Decoder(stream)
            messages, errors = decoder.read(convert_datetimes_to_dates=False)
            if errors:
                print(
                    f"FIT file read fail: {errors}. The file appears to be corrupted and will be removed."
                )
                os.remove(file_name)
                return
            if (
                messages.get("session_mesgs") is None
                or messages.get("session_mesgs")[0].get("total_distance") is None
            ):
                print(
                    f"Session message or total distance is missing when loading FIT. for file {self.file_names[0]}, we just ignore this file and continue"
                )
                return
            self._load_fit_data(messages)
        except Exception as e:  # noqa: BLE001
            print(
                f"Something went wrong when loading FIT. for file {self.file_names[0]}, we just ignore this file and continue"
            )
            print(str(e))

    def load_from_db(self, activity):
        # use strava as file name
        self.file_names = [str(activity.run_id)]
        start_time = datetime.datetime.strptime(
            activity.start_date_local, "%Y-%m-%d %H:%M:%S"
        )
        self.start_time_local = start_time
        self.end_time = start_time + activity.elapsed_time
        self.length = float(activity.distance)
        if IGNORE_BEFORE_SAVING:
            summary_polyline = filter_out(activity.summary_polyline)
        else:
            summary_polyline = activity.summary_polyline
        polyline_data = polyline.decode(summary_polyline) if summary_polyline else []
        self.polylines = [[s2.LatLng.from_degrees(p[0], p[1]) for p in polyline_data]]
        self.run_id = activity.run_id
        self.type = get_normalized_sport_type(activity.type)
        self.subtype = activity.subtype if hasattr(activity, "subtype") else None
        for field in BEST_EFFORT_DISTANCES:
            setattr(self, field, getattr(activity, field, None))
        # Load moving_dict from database
        self.moving_dict = {
            "distance": self.length,
            "moving_time": activity.moving_time,
            "elapsed_time": activity.elapsed_time,
            "average_speed": activity.average_speed or 0,
        }

    def bbox(self):
        """Compute the smallest rectangle that contains the entire track (border box)."""
        bbox = s2.LatLngRect()
        for line in self.polylines:
            for latlng in line:
                bbox = bbox.union(s2.LatLngRect.from_point(latlng.normalized()))
        return bbox

    @staticmethod
    def __make_run_id(time_stamp):
        return int(datetime.datetime.timestamp(time_stamp) * 1000)

    def _load_tcx_data(self, tcx, file_name):
        self.length = float(tcx.distance)
        time_values = [i.time for i in tcx.trackpoints]
        if not time_values:
            raise TrackLoadError("Track is empty.")

        self.start_time = tcx.start_time or time_values[0]
        self.end_time = tcx.end_time or time_values[-1]
        elapsed_time = tcx.duration or int(
            self.end_time.timestamp() - self.start_time.timestamp()
        )
        moving_time = self._calc_moving_time(tcx.trackpoints, 10)
        moving_time = moving_time or elapsed_time
        self.run_id = self.__make_run_id(self.start_time)
        self.average_heartrate = tcx.hr_avg
        polyline_container = []
        position_values = [(i.latitude, i.longitude) for i in tcx.trackpoints]
        if not position_values and int(self.length) == 0:
            raise Exception(  # noqa: TRY002
                f"This {file_name} TCX file do not contain distance and position values we ignore it"
            )
        if position_values:
            line = [s2.LatLng.from_degrees(p[0], p[1]) for p in position_values]
            self.polylines.append(line)
            polyline_container.extend([[p[0], p[1]] for p in position_values])
            self.polyline_container = polyline_container
            self.start_time_local, self.end_time_local = parse_datetime_to_local(
                self.start_time, self.end_time, polyline_container[0]
            )
            # get start point
            try:
                self.start_latlng = start_point(*polyline_container[0])
            except Exception as e:  # noqa: BLE001
                print(f"Error getting start point: {e}")
            self.polyline_str = polyline.encode(polyline_container)
        self.elevation_gain = tcx.ascent
        self.moving_dict = {
            "distance": self.length,
            "moving_time": datetime.timedelta(seconds=moving_time),
            "elapsed_time": datetime.timedelta(seconds=elapsed_time),
            "average_speed": self.length / moving_time if moving_time else 0,
        }

    def _calc_moving_time(self, trackpoints, seconds_threshold=10):
        moving_time = 0
        try:
            start_time = self.start_time
            for i in range(1, len(trackpoints)):
                if trackpoints[i].time - trackpoints[i - 1].time <= datetime.timedelta(
                    seconds=seconds_threshold
                ):
                    moving_time += (
                        trackpoints[i].time.timestamp() - start_time.timestamp()
                    )
                start_time = trackpoints[i].time
            return int(moving_time)
        except Exception as e:  # noqa: BLE001
            print(f"Error calculating moving time: {e}")
            return 0

    def _load_gpx_data(self, gpx):
        self.start_time, self.end_time = gpx.get_time_bounds()
        if self.start_time is None or self.end_time is None:
            # may be it's treadmill run, so we just use the start and end time of the extensions
            start_time_str = self._load_gpx_extensions_item(gpx, "start_time")
            end_time_str = self._load_gpx_extensions_item(gpx, "end_time")
            if start_time_str:
                self.start_time = datetime.datetime.fromisoformat(start_time_str)
            if end_time_str:
                self.end_time = datetime.datetime.fromisoformat(end_time_str)
            if self.start_time and self.end_time:
                self.start_time_local, self.end_time_local = parse_datetime_to_local(
                    self.start_time, self.end_time, None
                )
        # use timestamp as id
        self.run_id = self.__make_run_id(self.start_time)
        if self.start_time is None:
            raise TrackLoadError("Track has no start time.")
        if self.end_time is None:
            raise TrackLoadError("Track has no end time.")
        self.length = gpx.length_2d()
        moving_time = 0
        for t in gpx.tracks:
            for s in t.segments:
                moving_time += self._calc_moving_time(s.points, 10)
        gpx.simplify()
        if self.length == 0:
            self._load_gpx_extensions_data(gpx)
            return
        polyline_container = []
        heart_rate_list = []
        for t in gpx.tracks:
            if self.track_name is None:
                self.track_name = t.name
            if hasattr(t, "type") and t.type:
                self.type = "Run" if t.type == "running" else t.type
            for s in t.segments:
                try:
                    extensions = [
                        {
                            lxml.etree.QName(child).localname: child.text
                            for child in p.extensions[0]
                        }
                        for p in s.points
                        if p.extensions
                    ]
                    heart_rate_list.extend(
                        [
                            int(p["hr"]) if p.__contains__("hr") else None
                            for p in extensions
                            if extensions
                        ]
                    )
                    heart_rate_list = list(filter(None, heart_rate_list))
                except lxml.etree.XMLSyntaxError:
                    # Ignore XML syntax errors in extensions
                    # This can happen if the GPX file is malformed
                    pass
                line = [
                    s2.LatLng.from_degrees(p.latitude, p.longitude) for p in s.points
                ]
                self.polylines.append(line)
                polyline_container.extend([[p.latitude, p.longitude] for p in s.points])
                self.polyline_container = polyline_container
        # get start point
        try:
            self.start_latlng = start_point(*polyline_container[0])
        except Exception as e:  # noqa: BLE001
            print(f"Error getting start point: {e}")
        self.start_time_local, self.end_time_local = parse_datetime_to_local(
            self.start_time, self.end_time, polyline_container[0]
        )
        self.polyline_str = polyline.encode(polyline_container)
        self.average_heartrate = (
            sum(heart_rate_list) / len(heart_rate_list) if heart_rate_list else None
        )
        self.moving_dict = self._get_moving_data(gpx, moving_time)
        self.elevation_gain = gpx.get_uphill_downhill().uphill
        self._load_gpx_extensions_data(gpx)

    def _load_gpx_extensions_item(self, gpx, item_name):
        """
        Load a specific extension item from the GPX file.
        This is used to load specific data like distance, average speed, etc.
        """
        gpx_extensions = (
            {}
            if gpx.extensions is None
            else {
                lxml.etree.QName(extension).localname: extension.text
                for extension in gpx.extensions
            }
        )
        return (
            gpx_extensions.get(item_name)
            if gpx_extensions.get(item_name) is not None
            else None
        )

    def _load_gpx_extensions_data(self, gpx):
        gpx_extensions = (
            {}
            if gpx.extensions is None
            else {
                lxml.etree.QName(extension).localname: extension.text
                for extension in gpx.extensions
            }
        )
        self.length = (
            self.length
            if gpx_extensions.get("distance") is None
            else float(gpx_extensions.get("distance"))
        )
        self.average_heartrate = (
            self.average_heartrate
            if gpx_extensions.get("average_hr") is None
            else float(gpx_extensions.get("average_hr"))
        )
        self.moving_dict["average_speed"] = (
            self.moving_dict.get("average_speed", 0)
            if gpx_extensions.get("average_speed") is None
            else float(gpx_extensions.get("average_speed"))
        )
        self.moving_dict["distance"] = (
            self.moving_dict.get("distance", 0)
            if gpx_extensions.get("distance") is None
            else float(gpx_extensions.get("distance"))
        )

        self.moving_dict["moving_time"] = (
            self.moving_dict.get("moving_time", datetime.timedelta(0))
            if gpx_extensions.get("moving_time") is None
            else datetime.timedelta(seconds=float(gpx_extensions.get("moving_time")))
        )

        self.moving_dict["elapsed_time"] = (
            self.moving_dict.get("elapsed_time", datetime.timedelta(0))
            if gpx_extensions.get("elapsed_time") is None
            else datetime.timedelta(seconds=float(gpx_extensions.get("elapsed_time")))
        )

    def _load_fit_data(self, fit: dict):
        _polylines = []
        self.polyline_container = []
        session_messages = [
            session
            for session in fit["session_mesgs"]
            if session.get("total_distance") is not None
        ]
        message = self._merge_fit_session_messages(session_messages)
        self.start_time = datetime.datetime.fromtimestamp(
            (message["start_time"] + FIT_EPOCH_S), tz=datetime.UTC
        )
        self.run_id = self.__make_run_id(self.start_time)
        self.end_time = datetime.datetime.fromtimestamp(
            (message["start_time"] + FIT_EPOCH_S + message["total_elapsed_time"]),
            tz=datetime.UTC,
        )
        self.length = message["total_distance"]
        self.average_heartrate = message.get("avg_heart_rate", None)
        if message["sport"].lower() == "running":
            self.type = "Run"
        else:
            self.type = message["sport"].lower()
        self.subtype = message.get("sub_sport", None)

        self.elevation_gain = message.get("total_ascent", None)
        # moving_dict
        self.moving_dict["distance"] = message["total_distance"]
        self.moving_dict["moving_time"] = datetime.timedelta(
            seconds=(
                message["total_moving_time"]
                if "total_moving_time" in message
                else message["total_timer_time"]
            )
        )
        self.moving_dict["elapsed_time"] = datetime.timedelta(
            seconds=message["total_elapsed_time"]
        )
        self.moving_dict["average_speed"] = message.get(
            "enhanced_avg_speed"
        ) or message.get("avg_speed", 0)
        self.elevation_gain = (
            message["total_ascent"] if "total_ascent" in message else 0
        )
        if self.type == "Run" and not is_indoor_running_subtype(self.subtype):
            records = fit.get("record_mesgs", [])
            for field, distance in BEST_EFFORT_DISTANCES.items():
                setattr(
                    self,
                    field,
                    calculate_fastest_distance_time(records, distance),
                )
        for record in fit["record_mesgs"]:
            if "position_lat" in record and "position_long" in record:
                lat = record["position_lat"] / SEMICIRCLE
                lng = record["position_long"] / SEMICIRCLE
                _polylines.append(s2.LatLng.from_degrees(lat, lng))
                self.polyline_container.append([lat, lng])
        if self.polyline_container:
            self.start_time_local, self.end_time_local = parse_datetime_to_local(
                self.start_time, self.end_time, self.polyline_container[0]
            )
            self.start_latlng = start_point(*self.polyline_container[0])
            self.polylines.append(_polylines)
            self.polyline_str = polyline.encode(self.polyline_container)
        else:
            self.start_time_local, self.end_time_local = parse_datetime_to_local(
                self.start_time, self.end_time, None
            )

        # The FIT file created by Garmin
        if "file_id_mesgs" in fit:
            device_message = fit["file_id_mesgs"][0]
            if "manufacturer" in device_message:
                self.device = str(device_message["manufacturer"])
            if "garmin_product" in device_message:
                self.device += " " + str(device_message["garmin_product"])

    @staticmethod
    def _merge_fit_session_messages(session_messages):
        if not session_messages:
            raise TrackLoadError("Session message or total distance is missing.")
        if len(session_messages) == 1:
            return session_messages[0]

        merged = dict(session_messages[0])
        start_time = min(message["start_time"] for message in session_messages)
        end_time = max(
            message["start_time"] + message.get("total_elapsed_time", 0)
            for message in session_messages
        )
        total_timer_time = sum(
            message.get("total_timer_time", 0) for message in session_messages
        )
        merged["start_time"] = start_time
        merged["total_elapsed_time"] = end_time - start_time
        merged["total_timer_time"] = total_timer_time
        merged["total_distance"] = sum(
            message.get("total_distance", 0) for message in session_messages
        )
        merged["total_ascent"] = sum(
            message.get("total_ascent", 0) for message in session_messages
        )
        merged["total_descent"] = sum(
            message.get("total_descent", 0) for message in session_messages
        )

        moving_times = [
            message.get("total_moving_time") for message in session_messages
        ]
        if all(time is not None for time in moving_times):
            merged["total_moving_time"] = sum(moving_times)
        elif "total_moving_time" in merged:
            del merged["total_moving_time"]

        heart_rate_weights = [
            (message.get("avg_heart_rate"), message.get("total_timer_time", 0))
            for message in session_messages
            if message.get("avg_heart_rate") is not None
            and message.get("total_timer_time", 0) > 0
        ]
        if heart_rate_weights:
            total_weight = sum(weight for _, weight in heart_rate_weights)
            merged["avg_heart_rate"] = round(
                sum(hr * weight for hr, weight in heart_rate_weights) / total_weight
            )

        merged["enhanced_avg_speed"] = (
            merged["total_distance"] / total_timer_time if total_timer_time else 0
        )
        merged["avg_speed"] = merged["enhanced_avg_speed"]

        sports = {message.get("sport") for message in session_messages}
        sub_sports = [message.get("sub_sport") for message in session_messages]
        if len(sports) == 1:
            merged["sport"] = next(iter(sports))
        if "trail" in sub_sports:
            merged["sub_sport"] = "trail"

        return merged

    def append(self, other):
        """Append other track to self."""
        self.end_time = other.end_time
        self.length += other.length
        # TODO maybe a better way
        try:
            self.moving_dict["distance"] += other.moving_dict["distance"]
            self.moving_dict["moving_time"] += other.moving_dict["moving_time"]
            self.moving_dict["elapsed_time"] += other.moving_dict["elapsed_time"]
            self.polyline_container.extend(other.polyline_container)
            self.polyline_str = polyline.encode(self.polyline_container)
            self.moving_dict["average_speed"] = (
                self.moving_dict["distance"]
                / self.moving_dict["moving_time"].total_seconds()
            )
            self.file_names.extend(other.file_names)
            self.special = self.special or other.special
            self.average_heartrate = self.average_heartrate or other.average_heartrate
            self.elevation_gain = (
                self.elevation_gain if self.elevation_gain else 0
            ) + (other.elevation_gain if other.elevation_gain else 0)
        except Exception as e:  # noqa: BLE001
            print(
                f"something wrong append this {self.end_time},in files {self.file_names!s}: {e}"
            )

    @staticmethod
    def _get_moving_data(gpx, moving_time):
        moving_data = gpx.get_moving_data()
        elapsed_time = moving_data.moving_time
        moving_time = moving_time or elapsed_time
        return {
            "distance": moving_data.moving_distance,
            "moving_time": datetime.timedelta(seconds=moving_time),
            "elapsed_time": datetime.timedelta(seconds=elapsed_time),
            "average_speed": (
                moving_data.moving_distance / moving_time if moving_time else 0
            ),
        }

    def to_namedtuple(self, run_from="gpx"):
        d = {
            "id": self.run_id,
            "name": (self.track_name if self.track_name else ""),  # maybe change later
            "type": self.type,
            "subtype": (self.subtype if self.subtype else ""),
            "start_date": self.start_time.strftime("%Y-%m-%d %H:%M:%S"),
            "end": self.end_time.strftime("%Y-%m-%d %H:%M:%S"),
            "start_date_local": self.start_time_local.strftime("%Y-%m-%d %H:%M:%S"),
            "end_local": self.end_time_local.strftime("%Y-%m-%d %H:%M:%S"),
            "length": self.length,
            "average_heartrate": (
                int(self.average_heartrate) if self.average_heartrate else None
            ),
            "elevation_gain": (int(self.elevation_gain) if self.elevation_gain else 0),
            "map": run_map(self.polyline_str),
            "start_latlng": self.start_latlng,
        }
        if run_from == "fit":
            d.update({field: getattr(self, field) for field in BEST_EFFORT_DISTANCES})
        d.update(self.moving_dict)
        # return a nametuple that can use . to get attr
        return namedtuple("x", d.keys())(*d.values())
