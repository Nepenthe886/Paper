#include <kdl_parser/kdl_parser.hpp>
#include <kdl/chain.hpp>
#include <kdl/chainfksolverpos_recursive.hpp>
#include <kdl/frames.hpp>
#include <iostream>
#include <iomanip>
int main() {
  std::string path = "/home/nepenthe/zmf/Paper/paper_ws/install/bring_up/share/bring_up/robot/so101_new_calib_camera.urdf";
  KDL::Tree tree; kdl_parser::treeFromFile(path, tree);
  KDL::Chain chain; tree.getChain("base_link","gripper_frame_link",chain);
  for (auto qv : std::vector<std::vector<double>>{{0,0,0,0,0},{0,1.3,-1.25,-0.05,0}}) {
    KDL::JntArray q(5); for(int i=0;i<5;i++) q(i)=qv[i];
    std::cout << "=== q="; for (double v: qv) std::cout << v << " "; std::cout << "===\n";
    int nq=0;
    for (unsigned i=0;i<chain.getNrOfSegments();++i) {
      const auto& j=chain.getSegment(i).getJoint();
      unsigned prefix_joints = 0;
      for (unsigned k=0;k<=i;k++) if (chain.getSegment(k).getJoint().getType()!=KDL::Joint::None) prefix_joints++;
      KDL::JntArray qp(prefix_joints);
      unsigned idx=0; for (unsigned k=0;k<=i;k++) if (chain.getSegment(k).getJoint().getType()!=KDL::Joint::None) qp(idx++)=qv[std::min<unsigned>(idx,4)]; // wrong fill; fix below
      idx=0; for (unsigned k=0;k<=i;k++) if (chain.getSegment(k).getJoint().getType()!=KDL::Joint::None) { qp(idx)=qv[idx]; idx++; }
      KDL::Chain sub; for(unsigned k=0;k<=i;k++) sub.addSegment(chain.getSegment(k));
      KDL::ChainFkSolverPos_recursive fk(sub); KDL::Frame f; int rc=fk.JntToCart(qp,f);
      std::cout << std::setw(18) << chain.getSegment(i).getName() << " rc="<<rc
                << " p=(" << std::fixed << std::setprecision(4) << f.p.x() << "," << f.p.y() << "," << f.p.z() << ")";
      KDL::Vector z = f.M.UnitZ(); std::cout << " z=("<<z.x()<<","<<z.y()<<","<<z.z()<<")\n";
    }
  }
}
