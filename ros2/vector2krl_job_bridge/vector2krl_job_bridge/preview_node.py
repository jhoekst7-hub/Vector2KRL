"""Preview accepted-job-v2 paths as RViz MarkerArray line strips."""
from __future__ import annotations

import re

import rclpy
from geometry_msgs.msg import Point
from rclpy.node import Node
from rclpy.qos import DurabilityPolicy, QoSProfile, ReliabilityPolicy
from std_msgs.msg import ColorRGBA
from visualization_msgs.msg import Marker, MarkerArray

from .job_model import apply_placement, load_job, sample_path


_HEX_COLOR = re.compile(r"^#?([0-9a-fA-F]{6})$")


def _color(tool):
    color = tool.get("color", {})
    match = _HEX_COLOR.fullmatch(str(color.get("hex", ""))) if isinstance(color, dict) else None
    if not match:
        return (0.2, 0.85, 1.0, 1.0)
    value = match.group(1)
    return tuple(int(value[index:index + 2], 16) / 255.0 for index in (0, 2, 4)) + (1.0,)


class AcceptedJobPreview(Node):
    def __init__(self):
        super().__init__("vector2krl_job_preview")
        self.declare_parameter("job_file", "")
        self.declare_parameter("topic", "/vector2krl/preview")
        self.declare_parameter("chord_error_mm", 0.05)
        self.declare_parameter("max_spacing_mm", 2.0)
        self.declare_parameter("line_width_m", 0.0015)
        self.declare_parameter("apply_resolved_placement", True)
        job_file = self.get_parameter("job_file").get_parameter_value().string_value
        if not job_file:
            raise ValueError("set the job_file ROS parameter to an accepted-job JSON path")
        self.job = load_job(job_file)
        self.chord_error_mm = self.get_parameter("chord_error_mm").value
        self.max_spacing_mm = self.get_parameter("max_spacing_mm").value
        self.line_width_m = self.get_parameter("line_width_m").value
        if self.chord_error_mm <= 0 or self.max_spacing_mm <= 0 or self.line_width_m <= 0:
            raise ValueError("sampling tolerances and line_width_m must be positive")
        placement = self.job["placement"]
        self.apply_placement = (bool(self.get_parameter("apply_resolved_placement").value)
                                and placement["resolved"])
        if self.apply_placement:
            self.frame_id = self.job["parent_frame_id"]
        else:
            self.frame_id = self.job["frame_id"]
        qos = QoSProfile(depth=1,
                         reliability=ReliabilityPolicy.RELIABLE,
                         durability=DurabilityPolicy.TRANSIENT_LOCAL)
        topic = self.get_parameter("topic").get_parameter_value().string_value
        self.publisher = self.create_publisher(MarkerArray, topic, qos)
        self.markers = self._build_markers()
        self.publisher.publish(self.markers)
        self.get_logger().info(
            f"Published preview of {len(self.job['strokes'])} strokes in frame '{self.frame_id}'. "
            "This node only visualizes paths; it does not plan or execute robot motion.")

    def _build_markers(self):
        array = MarkerArray()
        for index, stroke in enumerate(self.job["strokes"]):
            path = stroke["curve_path"]
            xy = sample_path(path, self.chord_error_mm, self.max_spacing_mm)
            if len(xy) < 2:
                continue
            tool = self.job["tools"][stroke["tool_id"]]
            marker = Marker()
            marker.header.frame_id = self.frame_id
            marker.header.stamp = self.get_clock().now().to_msg()
            marker.ns = "vector2krl_contact_paths"
            marker.id = index
            marker.type = Marker.LINE_STRIP
            marker.action = Marker.ADD
            marker.pose.orientation.w = 1.0
            marker.scale.x = float(self.line_width_m)
            rgba = _color(tool)
            marker.color = ColorRGBA(r=rgba[0], g=rgba[1], b=rgba[2], a=rgba[3])
            marker.points = []
            for x_mm, y_mm in xy:
                if self.apply_placement:
                    x, y, z = apply_placement(
                        x_mm, y_mm, self.job["translation_mm"], self.job["rotation_xyzw"])
                else:
                    x, y, z = x_mm / 1000.0, y_mm / 1000.0, 0.0
                marker.points.append(Point(x=x, y=y, z=z))
            array.markers.append(marker)
        return array


def main(args=None):
    rclpy.init(args=args)
    node = None
    try:
        node = AcceptedJobPreview()
        rclpy.spin(node)
    except (OSError, ValueError) as exc:
        if node is not None:
            node.get_logger().error(str(exc))
        else:
            print(f"vector2krl preview: {exc}")
        raise SystemExit(2)
    finally:
        if node is not None:
            node.destroy_node()
        if rclpy.ok():
            rclpy.shutdown()

