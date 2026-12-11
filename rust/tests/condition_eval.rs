// Copyright 2026 Intrinsic Innovation LLC
//
// Licensed under the Apache License, Version 2.0 (the "License");
// you may not use this file except in compliance with the License.
// You may obtain a copy of the License at
//
//     http://www.apache.org/licenses/LICENSE-2.0
//
// Unless required by applicable law or agreed to in writing, software
// distributed under the License is distributed on an "AS IS" BASIS,
// WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
// See the License for the specific language governing permissions and
// limitations under the License.

use rosdistro_mcp::package_xml::{
    ConditionContext, PackageUrl, Person, PluginExport, evaluate_condition, parse_package_xml,
};

#[test]
fn rep149_condition_evaluator_handles_operators_precedence_and_quotes() {
    let ctx = ConditionContext::new("rolling", "ros2", Some(3));

    assert!(evaluate_condition("$ROS_VERSION == 2", &ctx).unwrap());
    assert!(!evaluate_condition("$ROS_VERSION == 1", &ctx).unwrap());
    assert!(evaluate_condition("$ROS_VERSION != 1", &ctx).unwrap());
    assert!(evaluate_condition("$ROS_PYTHON_VERSION == '3'", &ctx).unwrap());
    assert!(evaluate_condition("$ROS_DISTRO == \"rolling\"", &ctx).unwrap());
    assert!(
        evaluate_condition(
            "$ROS_VERSION == 2 and ($ROS_DISTRO == humble or $ROS_DISTRO == rolling)",
            &ctx
        )
        .unwrap()
    );
    // Precedence: `and` binds tighter than `or`
    assert!(
        evaluate_condition(
            "$ROS_DISTRO == rolling or $ROS_VERSION == 1 and $ROS_PYTHON_VERSION == 2",
            &ctx
        )
        .unwrap()
    );
    assert!(
        !evaluate_condition(
            "($ROS_DISTRO == rolling or $ROS_VERSION == 1) and $ROS_PYTHON_VERSION == 2",
            &ctx
        )
        .unwrap()
    );
    // Undefined variable defaults to empty string
    assert!(evaluate_condition("$UNDEFINED_VAR == ''", &ctx).unwrap());
    assert!(!evaluate_condition("$UNDEFINED_VAR != ''", &ctx).unwrap());
}

#[test]
fn parses_format_1_2_3_and_edge_cases() {
    let ctx = ConditionContext::new("rolling", "ros2", Some(3));

    // Format 1 with <run_depend>, XML entities, multi-line description, default catkin build_type
    let xml1 = r#"<?xml version="1.0"?>
    <package format="1">
      <name>legacy_pkg</name>
      <version>1.2.3</version>
      <description>
        Multi-line   description with &amp; entities &lt;ok&gt; &#65;.
      </description>
      <maintainer email="a@ros.org">Alice</maintainer>
      <author>Bob</author>
      <license>BSD</license>
      <url>https://example.org/default-website</url>
      <buildtool_depend>catkin</buildtool_depend>
      <run_depend>std_msgs</run_depend>
      <export>
        <deprecated/>
      </export>
    </package>"#;

    let p1 = parse_package_xml(xml1, &ctx).unwrap();
    assert_eq!(p1.format, 1);
    assert_eq!(p1.name, "legacy_pkg");
    assert_eq!(p1.version, "1.2.3");
    assert_eq!(
        p1.description,
        "Multi-line description with & entities <ok> A."
    );
    assert_eq!(p1.build_type, "catkin");
    assert!(p1.is_deprecated);
    assert_eq!(p1.deprecated.as_deref(), Some(""));
    assert_eq!(
        p1.maintainers,
        vec![Person {
            name: "Alice".to_string(),
            email: Some("a@ros.org".to_string())
        }]
    );
    assert_eq!(
        p1.authors,
        vec![Person {
            name: "Bob".to_string(),
            email: None
        }]
    );
    assert_eq!(
        p1.urls,
        vec![PackageUrl {
            url_type: "website".to_string(),
            url: "https://example.org/default-website".to_string()
        }]
    );
    assert_eq!(p1.dependencies_by_tag.build_export_depend, vec!["std_msgs"]);
    assert_eq!(p1.dependencies_by_tag.exec_depend, vec!["std_msgs"]);

    // Format 3 with conditional deps, conditional build_type, and plugin exports
    let xml3 = r#"<?xml version="1.0"?>
    <package format="3">
      <name>modern_pkg</name>
      <version>2.0.0</version>
      <description>Modern package</description>
      <maintainer email="m@ros.org">Maint</maintainer>
      <license>Apache-2.0</license>
      <license>MIT</license>
      <buildtool_depend condition="$ROS_VERSION == 2">ament_cmake</buildtool_depend>
      <buildtool_depend condition="$ROS_VERSION == 1">catkin</buildtool_depend>
      <depend condition="$ROS_VERSION == 2 and $ROS_PYTHON_VERSION == 3">rclcpp</depend>
      <exec_depend condition="$ROS_DISTRO == humble">humble_only_dep</exec_depend>
      <export>
        <build_type condition="$ROS_VERSION == 1">catkin</build_type>
        <build_type condition="$ROS_VERSION == 2">ament_cmake</build_type>
        <nav2_core plugin="${prefix}/planner.xml"/>
      </export>
    </package>"#;

    let p3 = parse_package_xml(xml3, &ctx).unwrap();
    assert_eq!(p3.build_type, "ament_cmake");
    assert!(!p3.is_deprecated);
    assert_eq!(p3.deprecated, None);
    assert_eq!(p3.licenses, vec!["Apache-2.0", "MIT"]);
    assert_eq!(p3.dependencies_by_tag.buildtool_depend, vec!["ament_cmake"]);
    assert_eq!(p3.dependencies_by_tag.build_depend, vec!["rclcpp"]);
    assert_eq!(p3.dependencies_by_tag.exec_depend, vec!["rclcpp"]);
    assert_eq!(
        p3.plugins,
        vec![PluginExport {
            tag: "nav2_core".to_string(),
            plugin: "${prefix}/planner.xml".to_string()
        }]
    );
}
