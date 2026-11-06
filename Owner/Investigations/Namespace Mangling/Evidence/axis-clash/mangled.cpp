// Hand-mangled form of plain.cpp: every namespace-level name prefixed with its
// namespace path, namespaces removed. Members (incl. the member alias) are NOT
// flattened. Expected: compiles; no two entities share a spelling at file scope.
enum class Rev_Appearance_Axis { Horizontal, Vertical };
struct C3DL_Machine_Axis final { int position = 0; };
struct C3DL_Signal_Image final { enum class Axis { X, Y }; };

struct C3DL_App_Calibration_GratingProbe final {
    using Axis = C3DL_Signal_Image::Axis;
    Axis axis = Axis::X;
    C3DL_Machine_Axis camera;
};

int C3DL_Gui_use(const C3DL_App_Calibration_GratingProbe& p) {
    return p.axis == C3DL_App_Calibration_GratingProbe::Axis::Y ? 1 : 0;
}

int main() { return C3DL_Gui_use({}); }
