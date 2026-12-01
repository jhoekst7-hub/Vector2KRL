# Vector2Robot accepted-job bridge

This is a small ROS 2 `ament_python` package for previewing an accepted
Vector2Robot job in RViz. It reads accepted-job schema v2 JSON and publishes
each engaged contact stroke as a `visualization_msgs/MarkerArray` line strip.
The package does not call the desktop app, and it does not plan or execute
robot motion.

## Build and run

Place this directory under a ROS 2 workspace's `src/` folder, then:

```bash
cd ~/ros2_ws
colcon build --packages-select vector2krl_job_bridge
source install/setup.bash
ros2 run vector2krl_job_bridge preview --ros-args -p job_file:=/path/to/accepted_job.json
```

In RViz, add a **MarkerArray** display for `/vector2krl/preview`. If placement
is unresolved, set the RViz fixed frame to the job's `frame_id` (usually
`artwork_xy`). If placement is resolved, the bridge applies the recorded
millimeter translation and quaternion, converts output coordinates to meters,
and publishes in `parent_frame_id`; that frame must exist in the ROS TF tree.

Parameters:

| Name | Default | Purpose |
| --- | --- | --- |
| `job_file` | empty | Path to accepted-job v2 JSON; required |
| `topic` | `/vector2krl/preview` | MarkerArray topic |
| `chord_error_mm` | `0.05` | Sampling deviation target |
| `max_spacing_mm` | `2.0` | Maximum spacing between preview points |
| `line_width_m` | `0.0015` | Marker line width in meters |
| `apply_resolved_placement` | `true` | Apply placement only when the job marks it resolved |

The preview publisher uses reliable, transient-local QoS so RViz can subscribe
after the job has loaded. Geometry types in accepted-job v2 are sampled in
millimeters; the ROS marker coordinates are meters, as expected by ROS tools.

## Current boundary

This first slice is deliberately a read-only visual bridge. It validates the
fields it consumes and supports line, circular/elliptical arc, cubic Bézier,
B-spline, and polyline paths. The desktop `accepted_plan.validate_plan` remains
the authoritative full job validator. No MoveIt planning, controller
configuration, collision checking, tool orientation resolution, or hardware
execution is included. Those should be separate stages after the preview and
frame mapping are verified in the target ROS 2 distribution and cell.

The package scaffold and pure Python model tests can run on this development
machine, but ROS 2, `colcon`, and RViz are not installed here. Before release,
replace the maintainer metadata in `package.xml` and `setup.py` with the
project's chosen contact.
