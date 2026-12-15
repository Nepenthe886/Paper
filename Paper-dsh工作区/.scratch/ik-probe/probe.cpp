#include <kdl_parser/kdl_parser.hpp>
#include <urdf_parser/urdf_parser.h>
#include <kdl/chain.hpp>
#include <kdl/chainfksolverpos_recursive.hpp>
#include <kdl/chainjnttojacsolver.hpp>
#include <kdl/jacobian.hpp>
#include <kdl/jntarray.hpp>
#include <kdl/frames.hpp>
#include <iostream>
#include <iomanip>
int main(int argc, char** argv) {
  std::string path = argc > 1 ? argv[1] : "/home/nepenthe/zmf/Paper/paper_ws/install/bring_up/share/bring_up/robot/so101_new_calib_camera.urdf";
  KDL::Tree tree; std::string err;
  if (!kdl_parser::treeFromFile(path, tree)) { std::cerr << "tree fail: " << err << "\n"; return 1; }
  KDL::Chain chain;
  if (!tree.getChain("base_link", "gripper_frame_link", chain)) { std::cerr << "chain fail\n"; return 1; }
  std::cout << "segments=" << chain.getNrOfSegments() << " joints=" << chain.getNrOfJoints() << "\n";
  for (unsigned i=0;i<chain.getNrOfSegments();++i) {
    const auto& seg=chain.getSegment(i); const auto& j=seg.getJoint();
    std::cout << "seg " << i << " name=" << seg.getName() << " joint=" << j.getName() << " type=" << j.getTypeName() << "\n";
  }
  urdf::ModelInterfaceSharedPtr model = urdf::parseURDFFile(path);
  KDL::JntArray q(chain.getNrOfJoints()); for (unsigned i=0;i<q.rows();++i) q(i)=0.0;
  // joint names in q order (KDL segments with non-None joints)
  int qi=0;
  for (unsigned i=0;i<chain.getNrOfSegments();++i) {
    const auto& j=chain.getSegment(i).getJoint();
    if (j.getType()!=KDL::Joint::None) {
      std::cout << "q[" << qi << "]=" << j.getName();
      auto uj = model->getJoint(j.getName());
      if (uj && uj->limits) std::cout << " limits=[" << uj->limits->lower << "," << uj->limits->upper << "] vel=" << uj->limits->velocity;
      std::cout << "\n"; ++qi;
    }
  }
  KDL::ChainFkSolverPos_recursive fk(chain);
  KDL::Frame f; if (fk.JntToCart(q,f) < 0) { std::cerr << "fk fail\n"; return 1; }
  std::cout << std::fixed << std::setprecision(9) << "FK(0) p=" << f.p.x()<<","<<f.p.y()<<","<<f.p.z()<<"\n";
  double x,y,z,w; f.M.GetQuaternion(x,y,z,w); std::cout << "FK(0) q="<<x<<","<<y<<","<<z<<","<<w<<"\n";
  KDL::ChainJntToJacSolver js(chain); KDL::Jacobian J(chain.getNrOfJoints());
  if (js.JntToJac(q,J) < 0) { std::cerr << "jac fail\n"; return 1; }
  std::cout << "J rows=" << J.rows() << " cols=" << J.columns() << "\n";
  std::cout << "link chain: ";
  for (unsigned i=0;i<chain.getNrOfSegments();++i) std::cout << chain.getSegment(i).getName() << " ";
  std::cout << "\n";
  // test a reachable pose from q_goal
  KDL::JntArray qg(5); qg(0)=0.35; qg(1)=0.25; qg(2)=-0.45; qg(3)=0.30; qg(4)=0.20;
  KDL::Frame fg; fk.JntToCart(qg,fg);
  double gx,gy,gz,gw; fg.M.GetQuaternion(gx,gy,gz,gw);
  std::cout << std::fixed << std::setprecision(9) << "FK(q_goal) p=" << fg.p.x()<<","<<fg.p.y()<<","<<fg.p.z()<<" q="<<gx<<","<<gy<<","<<gz<<","<<gw<<"\n";
  return 0;
}
