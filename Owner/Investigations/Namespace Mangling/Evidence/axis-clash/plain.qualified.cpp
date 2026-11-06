// Minimal reproduction of the 2026-11-06 Axis case as PLAIN C++ (what Clever's
// header lowering produces BEFORE the collision-qualify pass). Expected: compiles.
// Two namespace-level `Axis` exist (Machine::Axis, Rev::Appearance::Axis), and a
// nested Signal::Image::Axis is aliased as a member `Axis` of a struct.
namespace Rev::Appearance { enum class Axis { Horizontal, Vertical }; }
namespace C3DL::Machine { struct Axis final { int position = 0; }; }
namespace C3DL::Signal { struct Image final { enum class Axis { X, Y }; }; }

namespace C3DL::App::Calibration {
    struct GratingProbe final {
        using Axis = Signal::Image::Axis;      // member alias, the original spelling
        C3DL::Machine::Axis axis = C3DL::Machine::Axis::X;                   // C++ lookup: GratingProbe::Axis
        Machine::Axis camera;                  // the other Axis, qualified
    };
}

namespace C3DL::Gui {                           // the importer
    int use(const App::Calibration::GratingProbe& p) {
        return p.axis == App::Calibration::GratingProbe::Axis::Y ? 1 : 0;
    }
}

int main() { return C3DL::Gui::use({}); }
