#!/usr/bin/env python3
"""Send several coordinate targets through /ik_target (position mode) and print
the simulated joints + emulated follower target counts after each move."""
import json, os, signal, subprocess, sys, tempfile, time
from pathlib import Path
import rclpy
from rclpy.node import Node
from geometry_msgs.msg import PoseStamped
from sensor_msgs.msg import JointState

WS="/home/nepenthe/zmf/Paper/Paper-dsh工作区"
EMU=WS+"/.scratch/real-src/test/sts3215_emulator.py"
MOCK=WS+"/.scratch/real-gui/mock_camera.png"
LOG=Path(WS+"/.scratch/ik-test/multi_target"); LOG.mkdir(parents=True, exist_ok=True)
TARGETS=[(0.30,-0.10,0.25),(0.25,0.00,0.30),(0.35,0.10,0.18),(0.40,0.00,0.22)]

def pose(p):
    m=PoseStamped(); m.header.frame_id='base_link'; m.header.stamp.sec=int(time.time())
    m.pose.position.x,m.pose.position.y,m.pose.position.z=p; m.pose.orientation.w=1.0
    return m

class P(Node):
    def __init__(self):
        super().__init__('ik_multi_target_probe'); self.joints={}
        self.create_subscription(JointState,'/joint_states',lambda m:self.joints.update(zip(m.name,m.position)),20)
        self.pub=self.create_publisher(PoseStamped,'/ik_target',10)
    def wait(self,pred,t):
        end=time.time()+t
        while time.time()<end:
            rclpy.spin_once(self,timeout_sec=0.05)
            if pred(): return True
        return False

def main():
    env=os.environ.copy(); env.update({'ROS_DOMAIN_ID':'100','GAZEBO_MASTER_URI':'http://127.0.0.1:11400','HOME':WS+'/.scratch/home'}); env.pop('DISPLAY',None)
    os.environ['ROS_DOMAIN_ID']='100'; os.environ['GAZEBO_MASTER_URI']='http://127.0.0.1:11400'
    ready=LOG/'ready.txt'
    if ready.exists(): ready.unlink()
    emu=subprocess.Popen([sys.executable,EMU,'--mode','ch343','--ready-file',str(ready),'--state-file',str(LOG/'state.json'),'--run-seconds','70'],stdout=open(LOG/'emu.log','w'),stderr=subprocess.STDOUT,env=env,start_new_session=True)
    launch=None; node=None
    try:
        pty=None; end=time.time()+10
        while time.time()<end:
            if ready.exists():
                for line in ready.read_text().splitlines():
                    if line.startswith('PTY_SLAVE='): pty=line.split('=',1)[1].strip()
                if pty: break
            time.sleep(.1)
        assert pty
        lf=open(LOG/'launch.log','w')
        launch=subprocess.Popen(['ros2','launch','real_bring_up','bring_up.launch.py','rviz:=false','follower_port:='+pty,'camera_mock_image:='+MOCK,'ik_task_mode:=position'],stdout=lf,stderr=subprocess.STDOUT,env=env,start_new_session=True)
        rclpy.init(); node=P()
        assert node.wait(lambda: len(node.joints)==6,45)
        for i,p in enumerate(TARGETS):
            node.pub.publish(pose(p))
            time.sleep(2.5)
            for _ in range(4): rclpy.spin_once(node,timeout_sec=0.05)
            state=json.load(open(LOG/'state.json'))
            print('target',p,'joints',[round(node.joints[k],3) for k in ['shoulder_pan','shoulder_lift','elbow_flex','wrist_flex','wrist_roll','gripper']], 'follower target', state.get('target'), 'present', state.get('present'))
        print('MULTI_TARGET_DONE')
    finally:
        if node: node.destroy_node()
        if rclpy.ok(): rclpy.shutdown()
        for p in (launch,emu):
            if p and p.poll() is None:
                try: os.killpg(p.pid,signal.SIGINT)
                except ProcessLookupError: pass
        for p in (launch,emu):
            if p:
                try: p.wait(timeout=8)
                except subprocess.TimeoutExpired:
                    try: os.killpg(p.pid,signal.SIGKILL)
                    except ProcessLookupError: pass
                    p.wait(timeout=3)
main()
