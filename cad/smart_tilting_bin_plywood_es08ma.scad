/*
 * SMART TILTING BIN - computer-vision refuse sorter
 * Rotating-tilting tray mechanism (first prototype)
 *
 * Mechanical concept
 * ------------------
 *  - Fixed BASE: a central plate holds the 28BYJ-48 stepper (vertical shaft) and
 *    4 diagonal struts towards the enclosure. There is no disc under the tray,
 *    so objects fall freely into the containers.
 *  - YOKE (rotation): a U-shaped bar fixed to the 28BYJ-48 shaft. It only turns
 *    between 0 and 90 degrees and carries the ES08MA II servo and the tilt axis.
 *    Two microswitches provide homing at those two positions: a ramped cam lobe
 *    on the hub presses their radial buttons at a small radius (16 mm), so the
 *    stepper needs little torque. Hard stop posts limit the travel.
 *  - BEAM + TRAY (tilt): the horizontal beam is the tilt axis. One end is a
 *    simple pivot, the other is coupled to the ES08MA II horn (direct drive,
 *    90 degrees of servo travel = +/-45 degrees of tilt).
 *  - The tray is concave (parabolic) and has 2 "bites" on the sides where the
 *    refuse falls (perpendicular to the tilt axis). They work as a funnel
 *    towards the container. The ends of the tilt axis keep a solid rim.
 *  - 4 containers at 0/90/180/270 degrees around the axis (translucent ghosts).
 *  - YOKE STYLES (yoke_style): "wide" has arms outside the tray and the ES08MA II on the yoke;
 *    "compact" has a short yoke with arms under the tray (tray above the yoke) and the ES08MA II
 *    inside the tilting assembly, its shaft fixed to the +x arm. The compact style has a
 *    shorter beam and roughly a third of the rotating inertia.
 *    Compact style assembly: (1) centre the servo (1500 us) and slide it into the cradle from the
 *    open rear, M2 screws through its ears; (2) clamp the cradle on the end of the beam with two
 *    M3 x 20 bolts; (3) press the horn into the pocket of the +x arm; (4) with the left arm
 *    removed, insert the beam from the -x side holding the tray level, so the spline enters the
 *    horn, and fix the horn with its M2 screw through the arm; (5) slide the left arm over the
 *    pivot pin and screw it to the bar end (2 x M3); (6) bolt the tray and the counterweight.
 *  - COUNTERWEIGHT: a holder under the beam with a sliding steel bar.
 *  - "L" or "arch" SUPPORT (cam_support) for the overhead Logitech C170 camera,
 *    bolted to a diagonal strut of the base. Its front wall (user side) carries
 *    3 x 8 mm LEDs, below them the SSD1306 OLED (not in the kit) with an acrylic
 *    window and, under a lower shelf, the IR light angle sensor tilted towards
 *    the tray (ir_aim). The OLED shows the gestures to perform and the IR sensor
 *    can also detect a hand approaching to drop refuse.
 *
 * Positioning logic (the +/-45 degree tilt reaches 2 containers for each yaw):
 *    yaw 0   -> tilt +/-45 reaches the containers at 90 and 270 degrees (+/-Y)
 *    yaw 90  -> tilt +/-45 reaches the containers at 0 and 180 degrees  (+/-X)
 *    If the target container is already "in front" of the current position the
 *    tray only tilts. Otherwise it rotates 90 degrees, stops and then tilts.
 *
 * Convention: positive yaw = counterclockwise seen from above.
 *             positive tilt = the +Y side goes up (refuse falls towards -Y).
 *
 * Units: mm.
 * Usage: change `part` to export single parts to STL.
 *        Set `animate = true` and use View > Animate (FPS 20, Steps 400) to run
 *        the sorting simulation of the four refuse types.
 *
 * Dimensions of the commercial parts (28BYJ-48, ES08MA II, Logitech C170, SSD1306)
 * are typical values: check them against your own parts.
 */

// ------------------------------------------------------------------ PARAMETERS
part        = "yoke_motors";   // "assembly","tray","beam","yoke","base","counterweight","camera_support", and for yoke_style="compact": "left_arm","cradle", "ply_cutsheet" (2D, for laser/DXF/SVG), "hub_insert" (printed), "beam_exploded", "yoke_exploded", "arms_exploded", "cradle_exploded", "cradle_servo_exploded", "base_motor_switches", "yoke_motors"
yoke_style  = "wide";       // "wide": tray between wide arms, servo on the yoke (rotating part)
                               // "compact": short yoke with a central pedestal, tray above it,
                               //            servo inside the tilting assembly (less inertia on the stepper)
yaw         = 90;              // [0:90]    tray rotation (28BYJ-48)
tilt        = 0;               // [-45:45]  tray tilt (ES08MA II)
animate     = false;           // true: refuse deposition simulation (View > Animate)
show_bins   = false;           // ghost containers
show_hw     = true;           // motor, servo, horn, microswitches, sensors

// Plywood version of the compact-style parts "left_arm" and "cradle" (4 mm plywood sheet + 4 mm plywood strips glued on edge)
ply_parts   = true;           // true: left_arm and cradle in plywood; false: the original 3D-printed versions
ply_yoke    = true;           // true (compact style): the YOKE too in plywood (needs ply_parts = true for the left arm)
ply_beam    = true;           // true (compact style): the BEAM too in plywood (3 layers) with a 5 mm plastic shaft as the left pivot pin
pin_d       = 5;              // diameter of your plastic toy shaft
pin_len     = 21;             // length you cut it to (35 mm available): ~6.7 mm out of the beam, the rest glued inside
ply_t       = 4;              // plywood thickness: MEASURE YOURS (4 mm board is often 3.7-4.2 mm)
ply_tol     = 0.1;            // clearance per side in the slots for the tabs


$fn = 90;

compact = (yoke_style == "compact");

// ------------------------------------------------ REFUSE DEPOSITION SIMULATION
// Container i sits at angle 90*i: 0=+X Packaging, 1=+Y Paper, 2=-X Organic, 3=-Y General waste
bin_names = ["Packaging","Paper","Organic","General waste"];
seq = [1,3,0,2];   // demo order: Paper, General waste (no rotation), Packaging (rotates 90), Organic (no rotation)

function yaw_for(i)  = (i==0 || i==2) ? 90 : 0;     // containers on X -> yaw 90
function tilt_for(i) = (i==0 || i==3) ? 45 : -45;   // tilt + : refuse falls towards the local -Y side
function clamp01(x)  = min(max(x,0),1);
function ease(x)     = let(c = clamp01(x)) c*c*(3-2*c);

// Timeline: $t in [0,1) -> 4 refuse items, each with its phases (u in [0,1)):
//  0.00-0.12 the item drops onto the tray        0.12-0.25 computer vision (identifies it)
//  0.25-0.40 rotation of 90 deg if needed (stop) 0.40-0.56 tilt to +/-45 deg
//  0.52-0.68 the item slides through the bite    0.68-0.86 falls into the container
//  0.72-0.88 the tray returns to 0 deg           0.90-1.00 (last item) yaw returns to 0 (rest)
sim_k   = min(floor($t*4), 3);
sim_u   = $t*4 - sim_k;
sim_bin = seq[sim_k];
sim_prev_yaw = sim_k==0 ? 0 : yaw_for(seq[sim_k-1]);
sim_yaw_raw  = sim_prev_yaw + (yaw_for(sim_bin)-sim_prev_yaw)*ease((sim_u-0.25)/0.15);
sim_yaw  = sim_k==3 ? sim_yaw_raw*(1-ease((sim_u-0.90)/0.10)) : sim_yaw_raw;
sim_tilt = tilt_for(sim_bin)*(ease((sim_u-0.40)/0.16) - ease((sim_u-0.72)/0.16));

yaw_e  = animate ? sim_yaw  : yaw;
tilt_e = animate ? sim_tilt : tilt;

// Refuse kinematics
orad   = 8;                                  // approximate size of each refuse item
function zloc(d) = beam_h/2 + hub_h + zs(d) + tray_t + orad;
function rx(p,a) = [p[0], p[1]*cos(a)-p[2]*sin(a), p[1]*sin(a)+p[2]*cos(a)];
function rz(p,a) = [p[0]*cos(a)-p[1]*sin(a), p[0]*sin(a)+p[1]*cos(a), p[2]];
function world_pos(yw,tl,lp) = rz(rx(lp,tl)+[0,0,Zt], yw);
function rest_pos(i) = [96*cos(90*i), 96*sin(90*i), -140+orad];

function item_pos(j) =
    j > sim_k ? undef :
    j < sim_k ? rest_pos(seq[j]) :
    (sim_u < 0.12) ? world_pos(yaw_e, tilt_e, [0,0, zloc(0) + 100*(1-pow(sim_u/0.12,2))]) :
    (sim_u < 0.52) ? world_pos(yaw_e, tilt_e, [0,0, zloc(0)]) :
    (sim_u < 0.68) ?
        (let(s = (sim_u-0.52)/0.16,
             d = d_exit*s*s,
             sg = tilt_for(sim_bin) > 0 ? -1 : 1)
            world_pos(yaw_e, tilt_e, [0, sg*d, zloc(d)])) :
        (let(sg = tilt_for(sim_bin) > 0 ? -1 : 1,
             p0 = world_pos(yaw_for(sim_bin), tilt_for(sim_bin), [0, sg*d_exit, zloc(d_exit)]),
             pr = rest_pos(sim_bin),
             s  = clamp01((sim_u-0.68)/0.18))
            [p0[0]+(pr[0]-p0[0])*s, p0[1]+(pr[1]-p0[1])*s, p0[2]+(pr[2]-p0[2])*s*s]);

module item_shape(i) {
    if      (i==0) color("gold")      cylinder(d=14, h=16, center=true);              // can (packaging)
    else if (i==1) color("royalblue") rotate([25,35,10]) cube(13, center=true);       // crumpled paper
    else if (i==2) color("firebrick") sphere(r=orad);                                 // fruit (organic)
    else           color("gray")      sphere(r=orad, $fn=6);                          // general waste
}

module items() {
    for (j=[0:3]) {
        p = item_pos(j);
        if (!is_undef(p)) translate(p) item_shape(seq[j]);
    }
}

// Tray
tray_d     = 150;
R          = tray_d/2;
tray_t     = 3;      // thickness
dish_depth = 14;     // depth of the concavity (parabola)
bite_r     = 22;     // radius of each bite
bite_off   = 4;      // offset of the bite centre beyond the rim
hub_d      = 46;     // base that fixes the tray to the beam
hub_h      = 4;

// Tilt axis
Zt     = 60;         // height of the tilt axis above the base plate
beam_w = 14;
beam_h = (ply_beam && compact) ? 3*ply_t : 12;     // plywood beam: 3 layers
pivot_bore = (ply_beam && compact) ? pin_d + 0.3 : 6.4;   // hole of the left arm for the pivot pin

// Yoke
// wide   : arms outside the 150 mm tray (|x| = 83); the ES08MA II hangs on the +x arm.
// compact: arms under the tray (|x| = 50); the ES08MA II rides with the tray, its shaft is fixed to the +x arm.
AX    = compact ? 50 : 83;   // inner face of the arms (|x|)
arm_t = compact ? 6 : 4;     // arm thickness (wide: = thickness for the ES08MA II ears; compact: holds the horn pocket)

// ---------------------------------------------- SERVO: EMAX ES08MA II (12 g, metal gears)
// Values read from the manufacturer drawing (case 23 x 11.5 x 24, ear hole pitch 27.6, 19.65 / 15 height
// dimensions). The ones marked (~) were MEASURED ON THE DRAWING and are not dimensioned in it: check them
// with calipers on your own servo, they are the only ones you should need to touch.
sv_mass    = 12;             // g
sv_len     = 23;             // case length (along the ears)
sv_wid     = 11.5;           // case width
sv_h       = 19.65;          // main case height, below the z=0 face (datasheet 19.65)
sv_boss_h  = 24 - 19.65;     // gear-housing boss above z=0 (datasheet: total height 24)
sv_boss_len= 12;             // (~) boss length along the case, same width as the case
sv_sh_d    = 5.5;            // (~) output shoulder around the spline
sv_sh_h    = 1.1;            // (~) shoulder height above the boss; the horn hub sits on it
sv_spl_d   = 4.8;            // (~) spline diameter
sv_spl_top = sv_boss_h + sv_sh_h + 3.8;   // (~) spline tip above z=0 (3.8 mm inside the horn hub)
sv_off     = 5.5;            // (~) shaft to the near end of the case
sv_ear_z   = 2.95;           // ears: shaft-side face below z=0 (15 mm from the back face to the rear face of the ears, 1.7 thick)
sv_ear_t   = 1.7;            // (~) ear thickness
sv_hole    = [-7.3, 20.3];   // (~) ear holes along the case, from the shaft (pitch 27.6 from the datasheet)
sv_hole_d  = 2.1;            // (~) ear hole diameter
sv_ear_x   = [-9.8, 21.9];   // (~) ear ends (total about 31.7 mm)
sv_horn_w  = 6.8;            // horn bar width (single bar cut from the cross horn)
sv_horn_l  = 20;             // horn bar length. The full ES08MA II bar is ~23.7 mm on the drawing: TRIM it to this length
// Derived values (do not edit)
sv_win_w   = sv_wid + 0.8;               // window of the cradle / wide arm: width
sv_win_l   = sv_len + 0.6;               // window length
sv_z_top   = sv_off + 0.3;               // window edge on the shaft side (z, axis frame)
sv_z_bot   = -(sv_len - sv_off) - 0.3;   // window edge on the far side
sv_hz      = [-sv_hole[0], -sv_hole[1]]; // z of the ear holes (compact: tilt-axis frame; wide: add Zt)
// x of the servo z=0 face. compact: the output shoulder stops 0.4 mm short of the horn hub (at x = AX).
// wide: the ears rest on the outer face of the arm (AX + arm_t).
servo_xt   = compact ? AX - (sv_boss_h + sv_sh_h) - 0.4 : AX + arm_t - sv_ear_z;
// wide style: shift of the horn coupling disc relative to the ES08MA II version (hub 0.7 mm above the shoulder)
wide_dx    = servo_xt - (sv_boss_h + sv_sh_h) - 0.7 - (AX - 5.0);
beam_x1 = compact ? servo_xt - sv_h - 1 : AX-12.8+0.1+wide_dx;   // +x end of the beam (compact: 1 mm before the servo body)

// ---------------------------------------------- HOMING: RAMPED CAM + MICROSWITCHES
// CamdenBoss CSM40500A, button actuator: operating force 1.5 N max, pre-travel 0.8 mm max,
// over-travel 0.5 mm min, operating position 8.6 +/- 0.4 mm.
// A single ramped lobe on the yoke hub presses a radial button. The shallow ramp makes the
// motor torque requirement much lower than a flat finger, and the plateau limits the button
// depth (no crushing even if the motor keeps stepping). Each switch is mounted on radial
// slots to tune the operating point by hand (+/-0.4 mm tolerance).
// Angle (on the base) where each switch is pressed. The lobe is centred at 90 deg in the
// yoke frame -> switch A at 90 deg (yaw 0), switch B at 180 deg (yaw +90).
sw_angles  = [90, 180];
// Switch body from the manufacturer drawing (mm). Tangential axis starts at the terminal-1 end ("left").
sw_len      = 19.8;              // body length
sw_h        = 10.6;              // height of the raised part, on the button side
sw_h2       = 9.5;               // height of the lower part
sw_raised_l = 10.3;              // length of the raised part from the left end (approx., from the drawing)
sw_t        = 6.4;               // thickness (z)
sw_btn_pos  = 7;                 // button axis, measured from the left end
sw_btn      = 1.5;               // button protrusion above the raised part (the drawing shows ~1.2: check it)
sw_btn_w    = [2.3, 3.6];        // button size: along the body, along the thickness
sw_hole_d   = 2.3;               // mounting hole diameter (through the thickness)
sw_hole_pos = [4.6, 14.1];       // hole centres, measured from the left end (9.5 mm pitch)
sw_hole_h   = 3.0;               // hole centre height above the terminal face (approx., from the drawing)
sw_term     = [2.3, 11.1, 18.4]; // solder terminal positions, from the left end
sw_term_len = 3.6;               // terminal length
sw_slot     = 3;                 // length of the radial adjustment slots
r_tip      = 16;                 // radius of the free button tip (a small radius means less torque)
cam_lift   = 1.1;                // button depth on the plateau: above 0.8 mm (max pre-travel), below 1.3 mm
cam_gap    = 0.3;                // clearance between the cam base and the free button tip
cam_ramp   = 15;                 // ramp angle relative to the tangent (deg)
cam_plat   = 6;                  // plateau length (mm)
stop_os    = 3;                  // yaw overtravel allowed beyond 0 / 90 deg before the hard stop (deg)
post_d     = 3.2;                // hard stop post diameter
r_stop     = 14.8;               // radius of the hard stop posts (between the hub and the button tip)

// Derived cam geometry
cam_base      = r_tip - cam_gap;
cam_top       = r_tip + cam_lift;
cam_ramp_len  = (cam_top - cam_base)/tan(cam_ramp);              // tangential length of each ramp (mm)
cam_plat_half = (cam_plat/2)/r_tip*180/PI;                       // half plateau angle (deg)
cam_half      = (cam_plat/2 + cam_ramp_len)/r_tip*180/PI;        // half lobe angle (deg)
cam_center    = 90;                                              // lobe centre in the yoke frame
post_half     = (post_d/2)/r_stop*180/PI;
stop_angles   = [sw_angles[0] - stop_os - cam_half - post_half - 0.5,   // stops the lobe going below yaw 0
                 sw_angles[1] + stop_os + cam_half + post_half + 0.5];  // stops the lobe going above yaw 90
// Rough torque needed at the yoke to press the button (N*mm = mN*m), with friction coefficient 0.15
cam_torque    = 1.5*tan(cam_ramp + atan(0.15))*r_tip;

function cam_r(t) =   // cam radius at angle t (deg) from the lobe centre
    abs(t) >= cam_half ? cam_base :
    abs(t) <= cam_plat_half ? cam_top :
    cam_base + (cam_top-cam_base)*(cam_half-abs(t))/(cam_half-cam_plat_half);

module cam_lobe_2d() {
    outer = [for (t=[-cam_half:0.5:cam_half]) let(r=cam_r(t), a=cam_center+t) [r*cos(a), r*sin(a)]];
    inner = [for (t=[cam_half:-1:-cam_half]) let(a=cam_center+t) [10*cos(a), 10*sin(a)]];
    polygon(concat(outer, inner));
}

// Radius where the tray opens through the bite (the refuse leaves the tray here).
// Must come after R, bite_r and bite_off (OpenSCAD evaluates variables in order).
d_exit = R + bite_off - bite_r - 1;

// ------------------------------------------------------------------ COUNTERWEIGHT
// Printed holder under the beam + 15x15 mm steel bar (it slides through a
// through-cavity and is locked with an M3 grub screw). It balances the tray so
// the ES08MA II hardly works at rest.
cw_len     = compact ? 50 : 72;     // holder length (X axis); shorter in the compact style (the servo takes the +x side)
cw_cx      = compact ? ((ply_beam) ? -10.5 : -13) : 0;     // holder centre along the beam (compact: shifted towards -x)
cw_bolt    = (ply_beam && compact) ? 16.5 : cw_len/2 - 6;          // the two M3 fixing screws sit at cw_cx +/- cw_bolt
cw_out     = 24;     // outer section (Y and Z)
cw_cav     = 16;     // through cavity
cw_bar_len = compact ? 28 : 24;     // steel bar length (adjust with a scale; must be < cw_len - 16)
rho_pla    = 1.24e-3;   // g/mm3 (approx. PETG/PLA)
rho_steel  = 7.85e-3;   // g/mm3

// Rough estimate of the moments about the axis (g*mm)
m_plate  = (PI*R*R - 2*0.45*PI*bite_r*bite_r)*tray_t*rho_pla;
z_plate  = beam_h/2 + hub_h + dish_depth/2 + tray_t/2;
m_hub    = PI*pow(hub_d/2,2)*(hub_h+tray_t)*rho_pla;
z_hub    = beam_h/2 + (hub_h+tray_t)/2;
mom_tray = m_plate*z_plate + m_hub*z_hub;
m_holder = (cw_len*cw_out*cw_out - cw_len*cw_cav*cw_cav)*rho_pla;
z_cw     = beam_h/2 + cw_out/2;
mom_servo = compact ? sv_mass*(sv_len/2 - sv_off) : 0;     // compact: the servo hangs below the axis and tilts with the tray (g*mm)
mom_cw   = (m_holder + 15*15*cw_bar_len*rho_steel)*z_cw + mom_servo;
bar_ideal = max(0, (mom_tray - m_holder*z_cw - mom_servo)/(z_cw*15*15*rho_steel));

// ------------------------------------------- OVERHEAD CAMERA + IR + LED SUPPORT
// 20x20 profile (2020 aluminium or similar) on a diagonal strut (free of containers).
//   "L"    : one post on the cam_ang diagonal and a horizontal arm past the axis.
//   "arch" : arch with two posts on opposite diagonals (stiffer).
// In the local frame of the support: +x points from the axis to the post; the user
// stands on the -x side (that is why the LEDs face -x).
cam_support  = "L";            // "L" or "arch"
show_cam     = false;
cam_ang      = 45;             // 45, 135, 225 or 315 (where there is a strut)
cam_post_r   = 150;            // radius of the post on the strut
cam_dims     = [60.5, 70.3, 71]; // Logitech C170 (X, Y, height) from published data; check with your camera
cam_fov_diag = 58;             // C170: 58 deg diagonal FOV, fixed focus
cam_view_d   = 120;            // diameter of the tray area the camera must see
cage_wall    = 3;
cage_clear   = 0.6;
plate_t      = 4;
ir_dims      = [68.58,20.32,1.57]; // EVAL-CN0569-PMDZ (ADI wiki): length (Y axis), width (X axis), thickness
ir_pd_pitch  = 25.4;           // spacing of the two ADPD2140 photodiode sensors
ir_sp        = 5;              // height of the supports under the shelf
ir_hood_h    = 8;              // short hood (must not cut the angular field of view)
ir_wall      = 2.5;            // hood wall
ir_clear     = 0.5;            // clearance around the board
led_pitch    = 16;

// Lens height: a 4:3 camera has its short side = 0.6 * diagonal
cam_vfov   = 2*atan(0.6*tan(cam_fov_diag/2));
cam_dist   = (cam_view_d/2)/tan(cam_vfov/2);                 // lens -> tray plane
cam_lens_z = Zt + beam_h/2 + hub_h + tray_t + cam_dist;
plate_z    = cam_lens_z + 2*cage_wall + cam_dims[2] + 1 - cage_wall;  // underside of the head plate
arm_top    = plate_z + plate_t + 20;                         // total height of the post

// Front wall (user side): LEDs on top, OLED below and, on its underside, the IR sensor
panel_h    = 54;               // height of the wall hanging from the plate
panel_w    = 84;               // width of the wall (fits the 68.6 mm IR board)
led_z      = -13;              // height of the LED row relative to the underside of the plate
oled_pcb   = [27.5,27.5,1.6];  // SSD1306 0.96" module (approx.; check your module)
oled_win   = [24,13];          // display window
oled_hole  = [23,23.5];        // spacing of the M2 holes
oled_z     = -35;              // OLED centre relative to the underside of the plate
ir_head_x  = -57;              // x position of the IR sensor (under the shelf)
ir_aim     = atan(abs(ir_head_x)/(plate_z - panel_h - (Zt+beam_h/2+hub_h+tray_t)));  // tilt towards the tray centre

// ---------------------------------------------------------- COMPONENTS (mock-ups)
// 28BYJ-48: origin on the motor shaft, top face of the body at z = -3
module stepper28byj() {
    color("silver") translate([0,-8,-22]) cylinder(d=28, h=19);      // body (shaft offset 8 mm)
    color("silver") difference() {                                     // 35 mm mounting ears
        translate([-21,-8-3.5,-4]) cube([42,7,1]);
        for (x=[-17.5,17.5]) translate([x,-8,-5]) cylinder(d=4.2,h=3,$fn=24);
    }
    color("gold") translate([0,0,-3]) cylinder(d=9, h=1.5);           // collar
    color("gold") translate([0,0,-1.5]) intersection() {              // shaft with 2 flats
        cylinder(d=5, h=10);
        translate([-3,-1.5,0]) cube([6,3,10]);
    }
}

// Servo EMAX ES08MA II (12 g). Origin on the output shaft, z=0 = front (shaft side) face of the main case,
// case towards -z. Every dimension comes from the sv_* block (see "SERVO" in the parameters).
module servo() {
    color("royalblue") {
        translate([-sv_off, -sv_wid/2, -sv_h]) cube([sv_len, sv_wid, sv_h]);                 // main case
        translate([sv_ear_x[0], -sv_wid/2, -sv_ear_z-sv_ear_t]) difference() {               // ears
            cube([sv_ear_x[1]-sv_ear_x[0], sv_wid, sv_ear_t]);
            for (h=sv_hole) translate([h-sv_ear_x[0], sv_wid/2, -1]) cylinder(d=sv_hole_d, h=sv_ear_t+2, $fn=20);
        }
        translate([-sv_off, -sv_wid/2, 0]) cube([sv_boss_len, sv_wid, sv_boss_h]);          // gear housing (boss)
        cylinder(d=sv_sh_d, h=sv_boss_h+sv_sh_h);                                             // output shoulder
    }
    color("white") cylinder(d=sv_spl_d, h=sv_spl_top);                                        // splined shaft
}

module microswitch() {   // CSM40500A. Local frame: x radial (outwards), y tangential, z up; y=0 on the button axis. The button faces the hub.
    r_out = r_tip + sw_btn + sw_h;        // outer face (terminal side)
    y0    = -sw_btn_pos;                  // left end of the body
    color("red") {
        translate([r_out-sw_h,  y0,               0]) cube([sw_h,  sw_raised_l,         sw_t]);   // raised part
        translate([r_out-sw_h2, y0+sw_raised_l,   0]) cube([sw_h2, sw_len-sw_raised_l,  sw_t]);   // lower part
    }
    color("white") translate([r_tip, -sw_btn_w[0]/2, sw_t/2-sw_btn_w[1]/2]) cube([sw_btn+0.1, sw_btn_w[0], sw_btn_w[1]]);   // button
    color("gold") for (ty=sw_term) translate([r_out, y0+ty-0.3, sw_t/2-1.6]) cube([sw_term_len, 0.6, 3.2]);                   // solder terminals
}

module shaft_socket(h) { // double-D socket for the 28BYJ-48 shaft (diameter 5, flats 3 mm)
    intersection() {
        cylinder(d=5.3, h=h);
        translate([-5,-1.65,0]) cube([10,3.3,h]);
    }
}

// ---------------------------------------------------------------------- BASE
module base() {
    difference() {
        union() {
            translate([-40,-40,-3]) cube([80,80,3]);                   // motor plate
            for (a=[45:90:315]) rotate(a) translate([30,-5,-6]) cube([140,10,6]);  // struts
            for (a=stop_angles) rotate(a) translate([r_stop,0,-0.01]) cylinder(d=post_d, h=7, $fn=24);  // hard stops
        }
        // Radial slots for the microswitch screws (M2): they tune the button depth by hand
        for (a=sw_angles, hy=sw_hole_pos) rotate(a) hull() for (du=[-sw_slot/2, sw_slot/2])
            translate([r_tip+sw_btn+sw_h-sw_hole_h+du, hy-sw_btn_pos, -4]) cylinder(d=sw_hole_d+0.3, h=6, $fn=16);
        translate([0,0,-4]) cylinder(d=10, h=6);                       // hole for the collar
        for (x=[-17.5,17.5]) translate([x,-8,-4]) cylinder(d=4.2,h=6,$fn=24);   // M4 motor screws
    }
}

// ---------------------------------------------------------------------- YOKE
module arm(s) {
    x0 = s>0 ? AX : -AX-arm_t;
    cd = compact ? 26 : 36;                              // diameter of the boss around the tilt axis
    difference() {
        hull() {
            translate([x0,-11,10]) cube([arm_t,22,8]);
            translate([x0,0,Zt]) rotate([0,90,0]) cylinder(d=cd, h=arm_t);
        }
        if (s>0 && compact) {   // pocket that holds the (fixed) servo horn + access for its screw
            translate([AX-0.01,-(sv_horn_w+0.6)/2,Zt-(sv_horn_l+0.6)/2]) cube([4.6,sv_horn_w+0.6,sv_horn_l+0.6]);
            translate([AX-1,0,Zt]) rotate([0,90,0]) cylinder(d=4.2,h=arm_t+2,$fn=24);      // horn screw (M2) access
        } else if (s>0) {       // ES08MA II window + screws
            translate([AX-1,-sv_win_w/2,Zt+sv_z_bot]) cube([arm_t+2,sv_win_w,sv_win_l]);
            for (z=[Zt+sv_hz[0], Zt+sv_hz[1]]) translate([AX-1,0,z]) rotate([0,90,0]) cylinder(d=2.2,h=arm_t+2,$fn=20);
        } else {                // pivot bushing hole
            translate([x0-1,0,Zt]) rotate([0,90,0]) cylinder(d=pivot_bore,h=arm_t+2);
            if (compact) for (y=[-6,6]) translate([x0-1,y,14]) rotate([0,90,0]) cylinder(d=3.4,h=arm_t+2,$fn=20);  // M3 to the bar end
        }
    }
}

module yoke() { if (ply_yoke && compact) yoke_ply(); else yoke_print(); }
module yoke_print() {
    difference() {
        union() {
            translate([0,0,1]) cylinder(d=24, h=17);                           // hub
            translate([compact ? -AX : -(AX+arm_t),-11,10]) cube([(AX+arm_t)-(compact ? -AX : -(AX+arm_t)),22,8]);   // bottom bar
            arm(1);
            if (!compact) arm(-1);                                             // compact: the left arm is a separate part (arm_left)
            translate([0,0,1.5]) linear_extrude(height=4) cam_lobe_2d();       // ramped cam for the microswitches
        }
        translate([0,0,0.99]) shaft_socket(7.8);                               // 28BYJ-48 shaft
        translate([0,0,5]) rotate([0,90,0]) cylinder(d=2.9, h=20, $fn=24);     // M3 grub screw
        if (compact) for (y=[-6,6]) translate([-AX-1,y,14]) rotate([0,90,0]) cylinder(d=2.6,h=13,$fn=20);   // tapped M3 holes for the left arm
    }
}

// Compact style: removable left arm. After the servo spline is engaged in the horn, it slides over the
// pivot pin from the -x side and is fixed to the end of the bar with two M3 screws.
module arm_left_print() { arm(-1); }
module arm_left() { if (ply_parts) arm_left_ply(); else arm_left_print(); }

// -------------------------------------------------------- BEAM (tilt axis)
// Compact style only: cradle that carries the servo on the tilting side. A 4 mm plate holds the top
// of the servo body (the ears rest on its rear face) and two side rails join it to the beam.
// servo_xt (x of the servo z=0 face, shaft towards +x) is defined in the SERVO block.
cr_x0 = servo_xt - sv_ear_z;         // rear face of the plate (the ears rest on it)
cr_x1 = cr_x0 + 4;                   // front face of the plate (4 mm web; the boss goes through the window)

// The cradle is a separate part: the servo slides into it from the open rear, then the cradle slides
// over the end of the beam and is clamped with two M3 x 20 bolts (nuts in hex traps on the -y rail).
module servo_cradle() { if (ply_parts) servo_cradle_ply(); else servo_cradle_print(); }
module servo_cradle_print() {
    bx = [beam_x1-2.5, beam_x1-11];                               // bolt positions along the beam
    difference() {
        union() {
            translate([cr_x0,-11.2,cr_z0]) cube([cr_x1-cr_x0, 22.4, cr_z1-cr_z0]);                          // plate
            for (sy=[-1,1]) translate([beam_x1-14, sy>0 ? 7.2 : -11.2, -5.5]) cube([cr_x0-(beam_x1-14)+0.1, 4, 11]);   // rails
        }
        translate([cr_x0-1,-sv_win_w/2,sv_z_bot]) cube([cr_x1-cr_x0+2, sv_win_w, sv_win_l]);            // window for the servo body
        for (z=sv_hz) translate([cr_x0-1,0,z]) rotate([0,90,0]) cylinder(d=1.8,h=4,$fn=16);       // M2 self-tapping screws (blind)
        for (x=bx) translate([x,-12,0]) rotate([-90,0,0]) cylinder(d=3.4,h=24,$fn=20);                 // M3 bolts across the beam
        for (x=bx) translate([x,-11.21,0]) rotate([-90,0,0]) cylinder(d=6.4,h=2.7,$fn=6);              // nut traps (-y rail)
    }
}


// =====================================================================================
// PLYWOOD VERSION (compact style): "left_arm" and "cradle"
// -------------------------------------------------------------------------------------
// Sheet parts (4 mm plywood) + ribs (4 mm plywood strips, glued ON EDGE, grain along the length)
// that turn the flat plates into U (or T) sections.
// Loads here are tiny (a few N), so the ribs are there for stiffness and glue area, not strength.
//   left_arm : plate + 2 edge ribs on the outer face = U section. Same pivot bore and M3 holes
//              as the printed arm. The plate is 26 mm wide and reaches 4 mm below the yoke bar.
//   cradle   : web (with the servo window) + 2 side walls = U section, walls joined to the web
//              with tabs through slots (glue + tab). The walls are tall next to the web (they hold
//              the servo laterally) and narrow in the beam clamp zone. Nut-trap strip on the -y wall.
// Grain: plates with the grain along z (vertical); ribs and walls with the grain along their length.
// Screws: left arm M3 x 14-16 (washer). Clamp bolts M3 x 25. Servo ears M2 x 5 max (ears 1.7 + web 4 = 5.7 mm:
// they must not come out through the front face of the web).
// =====================================================================================
// ---- left arm
arm_w      = 26;                 // plate width (y); the printed arm is 22 mm at the bar
ply_yk     = ply_yoke;                      // plywood yoke: the arms are bolted with a foot on the bar plate (arms are only used in compact style)
if (compact && ply_yoke && !ply_parts) echo("WARNING: ply_yoke=true needs ply_parts=true (the printed left arm expects tapped holes in the yoke bar)");
arm_z0     = ply_yk ? 1+2*ply_t : 6;        // lower edge of the plate (plywood yoke: flush with the underside of the bar plate; printed yoke: bar z 10..18)
arm_rib_h  = 8;                  // rib height (outwards, perpendicular to the plate)
arm_rib_z0 = 19;                 // the ribs start above the yoke bar (clear of the M3 screw heads)
arm_x_in   = -AX;                // inner face: it touches the end of the yoke bar
arm_x_out  = -AX - ply_t;        // outer face of the plate
arm_rib_L  = Zt - arm_rib_z0;    // rib length (up to the tilt axis height)

module arm_outline_2d() {        // plane (y,z)
    union() {
        translate([-arm_w/2, arm_z0]) square([arm_w, Zt-arm_z0]);
        translate([0, Zt]) circle(d=arm_w);
    }
}
module foot_window_2d() {        // window for the tab of the foot (plywood yoke)
    translate([-(foot_tw/2+ply_tol), yk_bt-ply_tol]) square([foot_tw+2*ply_tol, ply_t+2*ply_tol]);
}
module arm_plate_2d() {          // left arm plate
    difference() {
        arm_outline_2d();
        translate([0, Zt]) circle(d=pivot_bore);                           // pivot pin of the beam
        if (ply_yk) foot_window_2d();
        else for (y=[-6,6]) translate([y,14]) circle(d=3.4, $fn=20);       // M3 into the printed yoke bar
    }
}
module arm_rib_2d() { square([arm_rib_L, arm_rib_h]); }   // L along the grain

// plate in the YZ plane, from x0 to x0+t / profile in the XZ plane, from y0 to y0+t
module ex_yz(x0, t) { translate([x0,0,0]) rotate([90,0,90]) linear_extrude(t) children(); }
module ex_xz(y0, t) { translate([0,y0+t,0]) rotate([90,0,0]) linear_extrude(t) children(); }

module arm_left_ply() {
    color("burlywood") ex_yz(arm_x_out, ply_t) arm_plate_2d();
    color("peru") for (y=[-arm_w/2, arm_w/2-ply_t])
        translate([arm_x_out-arm_rib_h, y, arm_rib_z0]) cube([arm_rib_h, ply_t, arm_rib_L]);
    if (ply_yk) color("peru") arm_foot_3d(-1);
}

// ---- cradle
cr_w       = 26.4;                    // web width (y): wider than the printed one (22.4) to leave wood around the slots
cr_z0      = sv_z_bot - 7.2;          // web bottom (7.2 mm below the window, as in the ES08MA II version)
cr_z1      = 12;                      // web top
cr_gap     = 0.2;                     // clearance wall <-> beam
cr_wall_in = beam_w/2 + cr_gap;       // inner face of the walls (|y|)
cr_rail_h  = 11;                      // wall height in the clamp zone
cr_tall_len= 10;                      // length (x) of the tall part of the wall, next to the web
cr_bx      = [beam_x1-2.5, beam_x1-11];     // M3 bolts across the beam (same holes in the beam)
cr_wx0     = cr_bx[1] - 4.5;                // start of the walls
cr_xb      = cr_x0 - cr_tall_len;           // where the tall part starts
cr_tab_len = ply_t - 0.2;                   // tabs: slightly shorter than the web thickness
cr_tabs_z  = [[sv_z_top+1.3, sv_z_top+4.3],[sv_z_bot-5.8, sv_z_bot-1.6]];    // tab z ranges (outside the servo window)
cr_tall_top= cr_tabs_z[0][1];               // top of the tall part = top of the upper tab (the tray dish is close above)
cr_nut_x0  = cr_bx[1] - 4.5;
cr_nut_x1  = cr_bx[0] + 4.5;

module cradle_web_2d() {          // plane (y,z)
    difference() {
        translate([-cr_w/2, cr_z0]) square([cr_w, cr_z1-cr_z0]);
        translate([-sv_win_w/2,sv_z_bot]) square([sv_win_w, sv_win_l]);       // servo window
        for (z=sv_hz) translate([0,z]) circle(d=1.8, $fn=16);                 // M2 pilot holes (servo ears)
        for (s=[-1,1], t=cr_tabs_z)                                          // slots for the wall tabs
            translate([s>0 ? cr_wall_in-ply_tol : -cr_wall_in-ply_t-ply_tol, t[0]-ply_tol])
                square([ply_t+2*ply_tol, t[1]-t[0]+2*ply_tol]);
    }
}
module cradle_wall_2d() {         // plane (x,z); same piece for both sides
    difference() {
        union() {
            translate([cr_wx0, -cr_rail_h/2]) square([cr_xb-cr_wx0+0.01, cr_rail_h]);   // beam clamp zone
            translate([cr_xb, cr_z0]) square([cr_x0-cr_xb, cr_tall_top-cr_z0]);         // tall zone
            for (t=cr_tabs_z) translate([cr_x0-0.01, t[0]]) square([cr_tab_len+0.01, t[1]-t[0]]);   // tabs
        }
        for (x=cr_bx) translate([x,0]) circle(d=3.4, $fn=24);                           // M3 clamp bolts
    }
}
module cradle_nut_2d() {          // plane (x,z): strip with hexagonal nut traps (glued on the -y wall, outer face)
    difference() {
        translate([cr_nut_x0, -cr_rail_h/2]) square([cr_nut_x1-cr_nut_x0, cr_rail_h]);
        for (x=cr_bx) translate([x,0]) circle(d=6.4, $fn=6);
    }
}

module servo_cradle_ply() {
    color("burlywood") ex_yz(cr_x0, ply_t) cradle_web_2d();
    color("peru") {
        ex_xz( cr_wall_in, ply_t) cradle_wall_2d();
        ex_xz(-cr_wall_in-ply_t, ply_t) cradle_wall_2d();
        ex_xz(-cr_wall_in-2*ply_t, ply_t) cradle_nut_2d();
    }
}

// =====================================================================================
// PLYWOOD YOKE (compact style)   ply_yoke = true
// -------------------------------------------------------------------------------------
// Stack (z):  hub layer 1 (with the cam lobe) 1..5 | hub layer 2 5..9 | bar plate 9..13 | bar ribs 13..18
//   - HUB: two 4 mm discs with a hexagonal hole. A small PRINTED INSERT (hub_insert: hex prism with the
//     double-D bore of the 28BYJ-48 shaft and the M3 grub screw) is glued into the hex hole. The grub
//     screw is reached through a notch in layer 2 (+x side). The ONLY printed part of the yoke.
//   - BAR: 4 mm plate + two edge ribs (5 mm high) = U section. Top at z = 18, as in the printed yoke.
//   - RIGHT ARM (horn): plate with the horn slot + cover disc (closed pocket, M2 screw access) + 2 ribs
//     + foot. LEFT ARM: see arm_left_ply. Both arms have a FOOT: a 4 mm plate that lies between the bar
//     ribs on the bar plate, with a tab through a window of the arm plate, and is bolted vertically
//     (2 x M3 x 12, heads on top, nuts under the bar plate, wrench access from below).
//   - Cam lobe: 4 mm (z 1..5; the printed one is z 1.5..5.5, the switch button covers z 1.4..5).
// =====================================================================================
yk_h1   = 1;                    // hub layer 1 (on the sliding washer)
yk_h2   = yk_h1 + ply_t;        // hub layer 2
yk_bl   = yk_h2 + ply_t;        // underside of the bar plate (9)
yk_bt   = yk_bl + ply_t;        // top of the bar plate (13)
yk_top  = 18;                   // top of the bar ribs (same as the printed bar)
yk_rib_h= yk_top - yk_bt;       // rib height (5)
yk_w    = 22;                   // bar width
yk_hub_d   = 24;                   // hub disc diameter (as the printed hub)
hub_af  = 14;                   // across flats of the printed insert (the hex hole is 0.2 larger)
yk_grub_z = yk_h2 + 1;          // height of the grub screw (inside the notch of layer 2)
foot_L  = 14;                   // foot length (towards the hub)
foot_tw = 10;                   // tab width
foot_w  = yk_w - 2*ply_t - 0.4; // foot width: fits between the bar ribs (0.2 mm per side)
foot_bolts = [4.5, 10.5];       // M3 bolts, measured from the inner face of the arm

module hex2d(af) { rotate(30) circle(d=af/cos(30), $fn=6); }    // flat on the +x side

module yk_hub1_2d() { difference() { union(){ circle(d=yk_hub_d); cam_lobe_2d(); } hex2d(hub_af+0.2); } }
module yk_hub2_2d() { difference() { circle(d=yk_hub_d); hex2d(hub_af+0.2); translate([hub_af/2-0.5,-2.5]) square([8,5]); } }
module yk_bar_2d() {
    difference() {
        translate([-AX,-yk_w/2]) square([2*AX, yk_w]);
        for (s=[-1,1], u=foot_bolts) translate([s*(AX-u),0]) circle(d=3.4, $fn=20);   // foot bolts
    }
}
module yk_rib_2d() { square([2*AX, yk_rib_h]); }                // grain along X

module foot_2d() {      // u along the foot, from the arm inner face towards the hub; v = y
    difference() {
        union() {
            translate([0,-foot_w/2]) square([foot_L, foot_w]);
            translate([-(ply_t-0.2),-foot_tw/2]) square([ply_t-0.2+0.01, foot_tw]);   // tab through the arm
        }
        for (u=foot_bolts) translate([u,0]) circle(d=3.4, $fn=20);
    }
}
module arm_foot_3d(s) {   // s=-1 left arm, +1 right arm
    translate([s*AX,0,yk_bt]) mirror([s>0 ? 1 : 0,0,0]) linear_extrude(ply_t) foot_2d();
}

// right arm
module arm_plate_r_2d() { difference() { arm_outline_2d(); translate([-(sv_horn_w+0.6)/2, Zt-(sv_horn_l+0.6)/2]) square([sv_horn_w+0.6, sv_horn_l+0.6]); foot_window_2d(); } }  // horn slot
module arm_cover_2d()   { difference() { translate([0,Zt]) circle(d=arm_w); translate([0,Zt]) circle(d=4.2,$fn=24); } }          // closes the pocket
arm_rib_r_L = Zt - arm_w/2 - arm_rib_z0;
module arm_right_ply() {
    color("burlywood") { ex_yz(AX, ply_t) arm_plate_r_2d(); ex_yz(AX+ply_t, ply_t) arm_cover_2d(); }
    color("peru") {
        for (y=[-arm_w/2, arm_w/2-ply_t]) translate([AX+ply_t, y, arm_rib_z0]) cube([arm_rib_h, ply_t, arm_rib_r_L]);
        arm_foot_3d(1);
    }
}

module hub_insert() {   // PRINTED: hex prism, double-D bore for the shaft, M3 grub screw
    translate([0,0,yk_h1]) difference() {
        rotate(30) cylinder(d=hub_af/cos(30), h=2*ply_t, $fn=6);
        translate([0,0,-0.01]) shaft_socket(7.8);
        translate([0,0,yk_grub_z-yk_h1]) rotate([0,90,0]) cylinder(d=2.9, h=20, $fn=24);
    }
}

module yoke_ply() {
    color("burlywood") {
        translate([0,0,yk_h1]) linear_extrude(ply_t) yk_hub1_2d();
        translate([0,0,yk_h2]) linear_extrude(ply_t) yk_hub2_2d();
        translate([0,0,yk_bl]) linear_extrude(ply_t) yk_bar_2d();
    }
    color("peru") for (y=[-yk_w/2, yk_w/2-ply_t]) translate([-AX, y, yk_bt]) cube([2*AX, ply_t, yk_rib_h]);
    arm_right_ply();
    color("darkorange") hub_insert();
}

// ---- 2D cut sheet (export as DXF/SVG: File > Export). ALL pieces are 4 mm plywood. Quantities in the comments.
// Grain: along X for the long strips (ribs, bar plate, walls, nut strip, feet); along Y (vertical) for the arm plates.
module at(x, y, mx, my) translate([x-mx, y-my]) children();     // put the piece's min corner at (x,y)
module ply_cutsheet() {
    // row 1: bar
    at(0,  0, -AX, -yk_w/2) yk_bar_2d();                                        // 1 x bar plate
    for (k=[0,1]) at(0, 26+k*9, 0, 0) yk_rib_2d();                              // 2 x bar rib
    // row 2: hub, feet, right-arm ribs
    at(0,  44, -yk_hub_d/2, -yk_hub_d/2) yk_hub1_2d();                                // 1 x hub layer 1 (with cam lobe)
    at(36, 44, -yk_hub_d/2, -yk_hub_d/2) yk_hub2_2d();                                // 1 x hub layer 2
    for (k=[0,1]) at(66, 44+k*18, -(ply_t-0.2), -foot_w/2) foot_2d();           // 2 x foot (left, right)
    for (k=[0,1]) at(90, 44+k*11, 0, 0) square([arm_rib_r_L, arm_rib_h]);       // 2 x right arm rib
    // row 3: arm plates and ribs
    at(0,   82, -arm_w/2, arm_z0) arm_plate_2d();                               // 1 x left arm plate
    at(30,  82, -arm_w/2, arm_z0) arm_plate_r_2d();                             // 1 x right arm plate (horn slot)
    at(60,  82, -arm_w/2, Zt-arm_w/2) arm_cover_2d();                           // 1 x right arm cover disc
    for (k=[0,1]) at(60, 112+k*11, 0, 0) arm_rib_2d();                          // 2 x left arm rib
    // row 3 (right): cradle
    at(112, 82, -cr_w/2, cr_z0) cradle_web_2d();                                // 1 x cradle web
    for (k=[0,1]) at(144, 82+k*40, cr_wx0, cr_z0) cradle_wall_2d();             // 2 x cradle wall
    at(112, 122, cr_nut_x0, -cr_rail_h/2) cradle_nut_2d();                      // 1 x nut strip
    // row 4: beam layers (3 x 4 mm)
    at(0, 162, bm_x0, -beam_w/2) bm_bot_2d();                                   // 1 x beam bottom skin
    at(0, 180, bm_x0, -beam_w/2) bm_mid_2d();                                   // 1 x beam middle layer
    at(0, 198, bm_x0, -beam_w/2) bm_top_2d();                                   // 1 x beam top skin
}

// =====================================================================================
// PLYWOOD BEAM (compact style)   ply_beam = true
// -------------------------------------------------------------------------------------
// 3 layers of 4 mm plywood glued face to face (= 12 mm, same outer size as the printed beam, so the tray,
// the counterweight, the cradle and the arms do not change):
//   bottom skin (z -6..-2) | middle layer (z -2..2) | top skin (z 2..6)
// PIVOT PIN: a 5 mm plastic toy shaft, cut to pin_len, slides into a slot of the MIDDLE layer that is open
// at the -x end, and is glued there (epoxy). The shaft is 5 mm but the layer is 4 mm, so the skins have a
// narrow groove over the shaft (it pokes 0.5 mm into it); the grooves also let you inject the glue.
// NUTS (no thread is ever cut in plywood):
//   tray bolts (x = -15, +15): nut in a hex hole of the BOTTOM skin (open at the bottom). Bolt from the tray: M3 x 20.
//   counterweight bolts (cw_cx +/- cw_bolt): nut in a hex hole of the TOP skin (open at the top). M3 x 35 from below.
//   cradle clamp bolts (across y): drilled through the glued beam, d3.2, where all 3 layers are solid.
// NOTE: with ply_beam the counterweight holder moves from cw_cx = -13 to -10.5 and its two screws from
// +/-19 to +/-16.5 (x = -27 and +6). The old left screw (x = -32) falls on top of the shaft, and the right one
// cannot go beyond x = 6 (cradle clamp bolts at 12.5 and 21.0). The 28 mm steel bar still clears both screws.
// =====================================================================================
bm_x0    = -(AX-3);                    // -x end of the beam
bm_len   = (AX-3) + beam_x1;
pin_out  = 3 + ply_t - 0.3;            // shaft beyond the beam end: 3 mm gap to the arm + its plate - 0.3 mm
pin_in   = pin_len - pin_out;          // shaft glued inside the beam
bm_slot  = pin_d + 0.3;                // slot in the middle layer
bm_groove= 3.2;                        // groove in the skins (chord of the shaft at the skin plane is 3.0)
nut_af   = 5.5 + 0.2;                  // M3 nut + clearance
bm_tray_x= [-15, 15];
bm_cw_x  = [cw_cx - cw_bolt, cw_cx + cw_bolt];
bm_clamp_x = [beam_x1-2.5, beam_x1-11];   // cradle bolts (same holes as the printed beam)

module bm_outline_2d() { translate([bm_x0, -beam_w/2]) square([bm_len, beam_w]); }
module bm_groove_2d()  { translate([bm_x0-1, -bm_groove/2]) square([pin_in+1, bm_groove]); }
module bm_slot_2d()    { translate([bm_x0-1, -bm_slot/2])   square([pin_in+1, bm_slot]); }
module bm_top_2d() { difference() { bm_outline_2d(); bm_groove_2d();
    for (x=bm_tray_x) translate([x,0]) circle(d=3.4, $fn=20);        // tray bolts (clearance)
    for (x=bm_cw_x)   translate([x,0]) hex2d(nut_af); } }            // counterweight nuts
module bm_mid_2d() { difference() { bm_outline_2d(); bm_slot_2d();
    for (x=concat(bm_tray_x, bm_cw_x)) translate([x,0]) circle(d=3.4, $fn=20); } }
module bm_bot_2d() { difference() { bm_outline_2d(); bm_groove_2d();
    for (x=bm_tray_x) translate([x,0]) hex2d(nut_af);                // tray nuts
    for (x=bm_cw_x)   translate([x,0]) circle(d=3.4, $fn=20); } }    // counterweight bolts (clearance)

module beam_ply() {
    color("burlywood") difference() {
        union() {
            translate([0,0,-beam_h/2])           linear_extrude(ply_t)             bm_bot_2d();
            translate([0,0,-beam_h/2+ply_t])     linear_extrude(beam_h-2*ply_t)    bm_mid_2d();
            translate([0,0,beam_h/2-ply_t])      linear_extrude(ply_t)             bm_top_2d();
        }
        for (x=bm_clamp_x) translate([x,-beam_w/2-1,0]) rotate([-90,0,0]) cylinder(d=3.2,h=beam_w+2,$fn=20);   // cradle bolts
    }
    color("silver") translate([bm_x0-pin_out,0,0]) rotate([0,90,0]) cylinder(d=pin_d, h=pin_len, $fn=32);   // the toy shaft
}
if (ply_beam && compact) echo(str("PLYWOOD BEAM: cut the shaft to ", pin_len, " mm (", pin_out, " out, ", pin_in, " glued in). Tray bolts M3x20 (min. ", beam_h/2+hub_h+tray_t + (beam_h/2-ply_t) + 2.4, " mm), counterweight bolts M3x35 (min. ", cw_out + beam_h/2 + (beam_h/2-ply_t) + 2.4, " mm), 2+2 M3 nuts."));


// ---- Exploded views for the assembly instructions: part = "yoke_exploded", "arms_exploded", "cradle_exploded"
module bolt_vis(l=12)  { color("dimgray") { cylinder(d=3, h=l, $fn=16); translate([0,0,l]) cylinder(d=5.5, h=2.4, $fn=20); } }  // M3 screw: tip at z=0, head up
module nut_vis()       { color("dimgray") rotate(30) cylinder(d=5.5/cos(30), h=2.4, $fn=6); }

module yoke_exploded() {      // hub (2 discs + printed insert) + bar plate + bar ribs
    color("darkorange") translate([0,0,-56]) hub_insert();                                              // 5: insert (printed)
    color("burlywood")  translate([0,0,-34]) translate([0,0,yk_h1]) linear_extrude(ply_t) yk_hub1_2d(); // 1: hub layer 1 (cam lobe)
    color("burlywood")  translate([0,0,-18]) translate([0,0,yk_h2]) linear_extrude(ply_t) yk_hub2_2d(); // 2: hub layer 2 (notch)
    color("burlywood")  translate([0,0,yk_bl]) linear_extrude(ply_t) yk_bar_2d();                       // 3: bar plate
    color("peru") translate([0,0,14]) for (y=[-yk_w/2, yk_w/2-ply_t]) translate([-AX, y, yk_bt]) cube([2*AX, ply_t, yk_rib_h]);   // 4: 2 ribs
    color("dimgray") translate([30,0,yk_grub_z-18]) rotate([0,-90,0]) { cylinder(d=3, h=6, $fn=16); }   // M3 grub screw (through the notch)
}

module arm_pieces_exploded(s, e=14) {
    if (s > 0) {
        color("burlywood") translate([e,0,0])   ex_yz(AX, ply_t) arm_plate_r_2d();
        color("burlywood") translate([2*e,0,0]) ex_yz(AX+ply_t, ply_t) arm_cover_2d();
        color("peru") translate([2*e,0,0]) for (y=[-arm_w/2, arm_w/2-ply_t]) translate([AX+ply_t, y, arm_rib_z0]) cube([arm_rib_h, ply_t, arm_rib_r_L]);
    } else {
        color("burlywood") translate([-e,0,0])  ex_yz(arm_x_out, ply_t) arm_plate_2d();
        color("peru") translate([-2*e,0,0]) for (y=[-arm_w/2, arm_w/2-ply_t]) translate([arm_x_out-arm_rib_h, y, arm_rib_z0]) cube([arm_rib_h, ply_t, arm_rib_L]);
    }
    color("sandybrown") translate([0,0,12]) arm_foot_3d(s);
    for (u=foot_bolts) { translate([s*(AX-u),0,yk_bt+ply_t+12+6]) bolt_vis(12);
                         translate([s*(AX-u),0,yk_bl-8-2.4]) nut_vis(); }
}
module arms_exploded() {       // bar (in place) + both arms taken apart
    color("burlywood") translate([0,0,yk_bl]) linear_extrude(ply_t) yk_bar_2d();
    color("peru") for (y=[-yk_w/2, yk_w/2-ply_t]) translate([-AX, y, yk_bt]) cube([2*AX, ply_t, yk_rib_h]);
    arm_pieces_exploded(1); arm_pieces_exploded(-1);
}

module cradle_exploded(d=18) {       // step 1: the plywood pieces (the tabs of the walls point at the slots of the web)
    color("burlywood") ex_yz(cr_x0, ply_t) cradle_web_2d();                                              // 1: web
    color("peru") translate([-d,0,0]) { ex_xz(cr_wall_in, ply_t) cradle_wall_2d();                       // 2: wall (+y)
                                        ex_xz(-cr_wall_in-ply_t, ply_t) cradle_wall_2d(); }              // 3: wall (-y)
    color("sandybrown") translate([-d,-16,0]) ex_xz(-cr_wall_in-2*ply_t, ply_t) cradle_nut_2d();         // 4: nut strip
}
module cradle_servo_exploded(d=40) { // step 2: the glued cradle + the servo entering from the rear through the window
    servo_cradle_ply();
    translate([servo_xt-d,0,0]) rotate([0,90,0]) servo();
    for (z=sv_hz) color("dimgray") translate([servo_xt-(sv_ear_z+sv_ear_t)-d-9,0,z]) rotate([0,90,0]) {   // 2 x M2 screws
        cylinder(d=2, h=5, $fn=12); translate([0,0,-1.6]) cylinder(d=3.8, h=1.6, $fn=16); }
}

// Exploded view of the plywood beam (for the assembly instructions): part = "beam_exploded"
module beam_exploded(gap=16) {
    color("peru")       translate([0,0,-beam_h/2-gap])             linear_extrude(ply_t)           bm_bot_2d();
    color("burlywood")  translate([0,0,-beam_h/2+ply_t])           linear_extrude(beam_h-2*ply_t)  bm_mid_2d();
    color("sandybrown") translate([0,0,beam_h/2-ply_t+gap])        linear_extrude(ply_t)           bm_top_2d();
    color("silver") translate([bm_x0-pin_out-22,0,0]) rotate([0,90,0]) cylinder(d=pin_d, h=pin_len, $fn=32);
    color("gray") for (x=bm_tray_x) translate([x,0,-beam_h/2-gap-8]) rotate(30) cylinder(d=nut_af/cos(30), h=2.4, $fn=6);
    color("gray") for (x=bm_cw_x)   translate([x,0,beam_h/2+gap+ply_t+5]) rotate(30) cylinder(d=nut_af/cos(30), h=2.4, $fn=6);
}

// Local frame: origin on the tilt axis
module beam() { if (ply_beam && compact) beam_ply(); else beam_print(); }
module beam_print() {
    discx = AX-12.8+wide_dx;   // wide style: horn coupling disc
    difference() {
        union() {
            translate([-(AX-3),-beam_w/2,-beam_h/2]) cube([(AX-3)+beam_x1, beam_w, beam_h]);
            translate([-(AX+3.5),0,0]) rotate([0,90,0]) cylinder(d=6, h=7);   // pivot
            if (!compact) translate([discx,0,0]) rotate([0,90,0]) cylinder(d=24, h=8);  // horn disc
        }
        if (compact) {
            for (x=[beam_x1-2.5, beam_x1-11]) translate([x,-beam_w/2-1,0]) rotate([-90,0,0]) cylinder(d=3.2,h=beam_w+2,$fn=20);   // cradle bolts
        } else {
            translate([AX-4.8-4.5+wide_dx,-(sv_horn_w+0.6)/2,-(sv_horn_l+2)/2]) cube([4.6,sv_horn_w+0.6,sv_horn_l+2]);   // horn pocket
            translate([discx-1,0,0]) rotate([0,90,0]) cylinder(d=3.2,h=10,$fn=24); // M2/M3 screw
        }
        for (x=[-15,15]) translate([x,0,-beam_h/2-1]) cylinder(d=2.6,h=beam_h+2,$fn=20); // tray fixing
        for (x=[cw_cx-cw_bolt, cw_cx+cw_bolt]) translate([x,0,-beam_h/2-1]) cylinder(d=2.6,h=9,$fn=20);  // counterweight fixing (blind)
    }
}

module horn() {   // wide style: single-arm horn inside its pocket in the beam disc (visual)
    color("white") translate([AX-4.8-4.0+wide_dx,0,0]) rotate([0,90,0]) cylinder(d=7, h=3.8);
    color("white") translate([AX-4.8-3.6+wide_dx,-sv_horn_w/2,-sv_horn_l/2]) cube([3.4,sv_horn_w,sv_horn_l]);
}

module horn_fixed() {   // compact style: the horn is fixed in the pocket of the +x arm (visual)
    color("white") translate([AX,0,0]) rotate([0,90,0]) cylinder(d=7, h=3.8);
    color("white") translate([AX,-sv_horn_w/2,-sv_horn_l/2]) cube([3.4,sv_horn_w,sv_horn_l]);
}

// ------------------------------------------------------------------- TRAY
function zs(r) = dish_depth*pow(r/R,2);

module dish() {
    N = 40;
    bottom = [for (i=[0:N]) let(r=R*i/N) [r, zs(r)]];
    top    = [for (i=[N:-1:0]) let(r=R*i/N) [r, zs(r)+tray_t]];
    rotate_extrude() polygon(concat(bottom, top));
}

// Local frame: origin on the tilt axis
module tray() {
    z0 = beam_h/2;
    difference() {
        union() {
            translate([0,0,z0+hub_h]) dish();
            translate([0,0,z0]) cylinder(d=hub_d, h=hub_h+tray_t+0.01);
        }
        for (a=[90,270]) rotate(a) translate([R+bite_off,0,0]) cylinder(r=bite_r, h=80);     // 2 bites (fall sides, perpendicular to the tilt axis)
        for (x=[-15,15]) translate([x,0,z0-1]) cylinder(d=3.4,h=hub_h+tray_t+2,$fn=20);
    }
}

// ----------------------------------------------------------------- COUNTERWEIGHT
// Local frame: origin on the tilt axis (it hangs under the beam).
// Maximum swing radius is about 32 mm: it leaves about 10 mm of clearance over the yoke (42 mm below the axis).
module counterweight() {
    z_top = -beam_h/2;
    translate([cw_cx,0,0]) difference() {
        translate([-cw_len/2, -cw_out/2, z_top-cw_out]) cube([cw_len, cw_out, cw_out]);
        translate([-cw_len/2-1, -cw_cav/2, z_top-cw_out/2-cw_cav/2]) cube([cw_len+2, cw_cav, cw_cav]);  // cavity
        for (x=[-cw_bolt,cw_bolt]) translate([x,0,z_top-cw_out-1]) cylinder(d=3.4, h=cw_out+2, $fn=20); // M3 to the beam
        for (x=[-15,15]) translate([x-cw_cx,0,z_top-6]) cylinder(d=4, h=8, $fn=20);                     // clearance for the tray screws
        translate([0,0,z_top-cw_out-1]) cylinder(d=2.6, h=6, $fn=20);                                   // M3 grub screw
    }
}

module counterweight_bar() {   // 15x15 steel bar (visual)
    translate([cw_cx-cw_bar_len/2, -7.5, -beam_h/2-cw_out/2-7.5]) cube([cw_bar_len, 15, 15]);
}

// IR sensor head: the mounting face is at z=0 and the sensor looks towards -z.
// The board is placed with its long axis along Y (left-right of the user).
ir_vis_x = ir_dims[1] + 2*ir_clear + 2*ir_wall;   // outer dimensions of the hood
ir_vis_y = ir_dims[0] + 2*ir_clear + 2*ir_wall;

module ir_head() {
    h = ir_sp + ir_dims[2] + ir_hood_h;
    color("orange") translate([0,0,-h]) difference() {                  // rectangular hood
        translate([-ir_vis_x/2,-ir_vis_y/2,0]) cube([ir_vis_x,ir_vis_y,h]);
        translate([-ir_dims[1]/2-ir_clear,-ir_dims[0]/2-ir_clear,-1])
            cube([ir_dims[1]+2*ir_clear, ir_dims[0]+2*ir_clear, h+2]);
        // Notch for the Pmod connector cable (+Y end)
        translate([-10, ir_dims[0]/2, h-ir_sp-ir_dims[2]-4]) cube([20, ir_wall+4, 8]);
    }
    // End supports (printed clips): the ADI page gives no mounting holes
    color("orange") for (sy=[-1,1]) translate([-4,sy*(ir_dims[0]/2-3)-3,-ir_sp]) cube([8,6,ir_sp]);
    if (show_hw) {
        // PCB 68.58 x 20.32 x 1.57
        color("green") translate([-ir_dims[1]/2,-ir_dims[0]/2,-ir_sp-ir_dims[2]]) cube([ir_dims[1],ir_dims[0],ir_dims[2]]);
        // Two ADPD2140 sensors 25.4 mm apart with their baffles (approximate position; see the assembly drawing)
        for (sy=[-1,1]) translate([0,sy*ir_pd_pitch/2,-ir_sp-ir_dims[2]]) {
            color("black") translate([-3,-3,-1.2]) cube([6,6,1.2]);
            color("dimgray") translate([0,0,-4]) difference() {
                translate([-5,-5,0]) cube([10,10,4]);
                translate([-3.2,-3.2,-1]) cube([6.4,6.4,6]);
            }
        }
        // Infrared LED (approximate position, in the centre)
        color("darkred") translate([0,0,-ir_sp-ir_dims[2]]) translate([0,0,-1.5]) cylinder(d=3,h=1.5,$fn=20);
        // I2C Pmod 1x6 connector (15.24 mm long) at the +Y end (approximate position)
        color("gold") translate([-(15.24+2.6)/2,ir_dims[0]/2-3,-ir_sp-ir_dims[2]-2.5]) cube([15.24+2.6,2.6,2.5]);
    }
}

// Front wall with 3 x 8 mm LEDs, an OLED with an acrylic window and a lower shelf for the IR sensor
module front_panel() {
    xo = -75;   // outer face, towards the user
    color("orange") translate([0,0,plate_z]) difference() {
        union() {
            translate([xo,-panel_w/2,-panel_h]) cube([4,panel_w,panel_h]);   // wall
            translate([xo,-panel_w/2,-panel_h]) cube([36,panel_w,5]);        // IR sensor shelf
        }
        for (i=[-1:1]) translate([xo-1,i*led_pitch,led_z]) rotate([0,90,0]) cylinder(d=8.2,h=6,$fn=32);   // LEDs
        translate([xo-1,-oled_win[0]/2,oled_z-oled_win[1]/2]) cube([6,oled_win[0],oled_win[1]]);          // OLED window
        translate([xo-1,-15,oled_z-9.5]) cube([2.5,30,19]);                                               // 1.5 mm acrylic recess
        for (dx=[-1,1], dy=[-1,1]) translate([xo-1,dx*oled_hole[0]/2,oled_z+dy*oled_hole[1]/2])
            rotate([0,90,0]) cylinder(d=2.2,h=6,$fn=20);                                                  // OLED M2 holes
    }
}

// ------------------------------------------------ OVERHEAD CAMERA + IR + LED SUPPORT
module camera_support() {
    ia  = (cam_support == "arch");
    cx  = cam_dims[0] + 2*cage_clear;
    cy  = cam_dims[1] + 2*cage_clear;
    cage_h = plate_z - (cam_lens_z - cage_wall);
    rotate(cam_ang) {
        // Posts with a foot bolted to the diagonal strut (4 x M4)
        for (s = ia ? [1,-1] : [1]) translate([s*cam_post_r,0,0]) {
            color("silver") translate([-10,-10,5]) cube([20,20,arm_top-5]);
            color("dimgray") translate([-25,-25,0]) difference() {
                cube([50,50,5]);
                for (dx=[-18,18], dy=[-18,18]) translate([25+dx,25+dy,-1]) cylinder(d=4.2,h=7,$fn=20);
            }
        }
        // Arm / arch
        color("silver") translate([ia ? -(cam_post_r+10) : -70, -10, plate_z+plate_t])
            cube([ia ? 2*(cam_post_r+10) : cam_post_r+10+70, 20, 20]);
        // Head plate (fixed to the profile with 4 x M4)
        color("orange") translate([-75,-45,plate_z]) cube([120,90,plate_t]);
        // Camera cage: the lens looks down, centred on the axis
        color("orange") translate([0,0,cam_lens_z-cage_wall]) difference() {
            translate([-cx/2-cage_wall, -cy/2-cage_wall, 0]) cube([cx+2*cage_wall, cy+2*cage_wall, cage_h]);
            translate([-cx/2,-cy/2,cage_wall]) cube([cx,cy,cage_h]);
            translate([0,0,-1]) cylinder(d=30, h=cage_wall+2);                         // lens window
            translate([cx/2-1,-7,cage_h-30]) cube([cage_wall+2,14,20]);                // USB cable exit
        }
        // Front wall: LEDs on top, OLED below and a lower shelf for the IR sensor
        front_panel();
        // IR sensor under the shelf, tilted to aim at the tray centre
        translate([ir_head_x,0,plate_z-panel_h]) {
            color("orange") hull() {                                  // tilt wedge
                translate([-ir_vis_x/2,-ir_vis_y/2,-0.01]) cube([ir_vis_x,ir_vis_y,0.01]);
                rotate([0,-ir_aim,0]) translate([-ir_vis_x/2,-ir_vis_y/2,-0.01]) cube([ir_vis_x,ir_vis_y,0.01]);
            }
            rotate([0,-ir_aim,0]) ir_head();
        }
        if (show_hw) {
            cols = ["limegreen","orange","red"];
            for (i=[0:2]) translate([-71,(i-1)*led_pitch,plate_z+led_z]) {
                color(cols[i]) rotate([0,-90,0]) cylinder(d=8,h=8,$fn=32);
                color("dimgray") rotate([0,90,0]) cylinder(d=10,h=12,$fn=32);
            }
            // SSD1306 OLED: glass against the inner face of the wall, PCB behind
            color("black") translate([-71,-13.5,plate_z+oled_z-7.5]) cube([1.4,27,15]);
            color("navy")  translate([-71+1.4,-oled_pcb[0]/2,plate_z+oled_z-oled_pcb[1]/2]) cube([oled_pcb[2],oled_pcb[0],oled_pcb[1]]);
            // Camera (bounding volume and lens)
            color("black",0.55) translate([-cam_dims[0]/2,-cam_dims[1]/2,cam_lens_z]) cube(cam_dims);
            color("navy") translate([0,0,cam_lens_z-0.5]) cylinder(d=14,h=2);
        }
    }
}

// ----------------------------------------------------------------- CONTAINERS
module bins() {
    cols = ["gold","royalblue","saddlebrown","gray"];   // Packaging, Paper, Organic, General waste
    for (i=[0:3]) rotate(i*90) color(cols[i], 0.25) translate([46,-40,-140]) cube([100,80,130]);
}

// ------------------------------------------------------------------- ASSEMBLY
module assembly() {
    color("dimgray") base();
    if (show_hw) {
        stepper28byj();
        color("black") translate([0,0,0]) cylinder(d=26,h=1);                    // sliding washer
        for (a=sw_angles) rotate(a) microswitch();
    }
    rotate([0,0,yaw_e]) {
        color("orange") yoke();
        if (compact) color("orange") arm_left();
        if (show_hw && !compact) translate([servo_xt,0,Zt]) rotate([0,-90,0]) rotate([0,0,180]) servo();
        if (show_hw && compact) translate([0,0,Zt]) horn_fixed();
        translate([0,0,Zt]) rotate([tilt_e,0,0]) {
            color("steelblue") beam();
            if (compact) color("lightsteelblue") servo_cradle();
            color("seagreen") tray();
            color("slategray") counterweight();
            if (show_hw) {
                if (compact) translate([servo_xt,0,0]) rotate([0,90,0]) servo();   // the servo tilts with the tray
                else horn();
                color("dimgray") counterweight_bar();
            }
        }
    }
    if (show_cam) camera_support();
    if (show_bins) bins();
    if (animate) items();
}

// -------------------------------------------------------------------- OUTPUT
if      (part=="assembly")        assembly();
else if (part=="tray")            tray();
else if (part=="beam")            beam();
else if (part=="yoke")            yoke();
else if (part=="base")            base();
else if (part=="counterweight")   counterweight();
else if (part=="left_arm")        arm_left();      // compact style only
else if (part=="cradle")          servo_cradle();  // compact style only
else if (part=="camera_support")  camera_support();
else if (part=="ply_cutsheet")    ply_cutsheet();   // 2D: export DXF/SVG for the laser
else if (part=="beam_exploded")    beam_exploded();
else if (part=="yoke_exploded")    yoke_exploded();
else if (part=="arms_exploded")    arms_exploded();
else if (part=="cradle_exploded")  cradle_exploded();
else if (part=="cradle_servo_exploded") cradle_servo_exploded();
else if (part=="hub_insert")      hub_insert();     // the only PRINTED part of the plywood yoke
else if (part=="base_motor_switches")  {base();        stepper28byj();
        color("black") translate([0,0,0]) cylinder(d=26,h=1);                    // sliding washer
        for (a=sw_angles) rotate(a) microswitch();}
else if (part=="yoke_motors")  { yoke();       stepper28byj();
        color("black") translate([0,0,0]) cylinder(d=26,h=1);                    // sliding washer
        translate([servo_xt,0,Zt]) rotate([0,-90,0]) rotate([0,0,180]) servo();
        }
else if (part=="yoke_motors_compact") { 
            yoke(); 
            stepper28byj();
            arm_left();
            translate([0,0,Zt]) rotate([tilt_e,0,0]) {
            color("steelblue") beam();
            if (compact) color("lightsteelblue") servo_cradle();
            translate([servo_xt,0,0]) rotate([0,90,0]) servo();   // the servo tilts with the tray
                          
            
            }
}
else if (part=="base_motor_switches_cam")  {base(); color("royalblue") yoke();       stepper28byj();
        color("black") translate([0,0,0]) cylinder(d=26,h=1);                    // sliding washer
        for (a=sw_angles) rotate(a) microswitch();}
        

echo(str("Yoke style: ", yoke_style, " | arms at |x| = ", AX, " mm"));
echo(str("Tray diameter ", tray_d, " mm | tilt axis at ", Zt, " mm | yaw=", yaw_e, " tilt=", tilt_e));
echo(str("Balance: tray moment ~ ", round(mom_tray), " g*mm | counterweight ~ ", round(mom_cw),
         " g*mm | balancing bar ~ ", round(bar_ideal*10)/10, " mm (about 10-20 % more makes the tray rest at 0 deg)"));
echo(str("Homing cam: lobe ", round(2*cam_half*10)/10, " deg wide, ramp ", cam_ramp, " deg, estimated torque to press the switch ~ ",
         round(cam_torque*10)/10, " mN*m (28BYJ-48 rated >34.3 mN*m at 120 Hz, plus yoke friction)"));
echo(str("IR sensor: tilt towards the tray ~ ", round(ir_aim*10)/10, " deg"));
echo(str("Camera: lens at ", round(cam_lens_z), " mm (", round(cam_dist), " mm above the tray, sees a diameter of ", cam_view_d,
         " mm) | total support height ~ ", round(arm_top), " mm | type: ", cam_support));
if (animate) echo(str("Refuse: ", bin_names[sim_bin], " -> container at ", 90*sim_bin, " deg | yaw=", round(yaw_e), " tilt=", round(tilt_e)));