from launch import LaunchDescription
from launch.actions import DeclareLaunchArgument, OpaqueFunction
from launch.conditions import IfCondition
from launch.substitutions import LaunchConfiguration
from launch_ros.actions import Node

def _setup(context, *args, **kwargs):
    rviz = LaunchConfiguration('rviz')
    print('DEBUG rviz perform =', repr(rviz.perform(context)), flush=True)
    node = Node(package='rviz2', executable='rviz2', name='rviz2', output='screen',
                arguments=['-d', '/home/nepenthe/zmf/Paper/Paper-dsh工作区/.scratch/real-src/bring_up/config/leader.rviz'],
                condition=IfCondition(rviz),
                parameters=[{'use_sim_time': False}])
    return [node]

def generate_launch_description():
    return LaunchDescription([
        DeclareLaunchArgument('rviz', default_value='true'),
        OpaqueFunction(function=_setup),
    ])
