from flask import Flask, render_template, request, redirect, jsonify, Response, send_from_directory
from flask_login import LoginManager, login_user, logout_user, login_required, current_user
from database import db, User, Timetable, AttendanceSession, AttendanceRecord, Settings, LeaveRequest, BoostRequest
from datetime import datetime, timedelta, date
from dotenv import load_dotenv
import os, json, base64, csv, io, smtplib
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from email.mime.base import MIMEBase
from email import encoders

load_dotenv()

app = Flask(__name__)
app.secret_key = "bunk_prevention_secret"
app.config['SQLALCHEMY_DATABASE_URI'] = 'sqlite:///bunk.db'
app.config['SQLALCHEMY_TRACK_MODIFICATIONS'] = False
app.config['UPLOAD_FOLDER'] = 'static/images'

db.init_app(app)

login_manager = LoginManager()
login_manager.init_app(app)
login_manager.login_view = 'login'

@login_manager.user_loader
def load_user(user_id):
    return User.query.get(int(user_id))

DEFAULT_PERIODS = [
    {"period": 1, "start": "09:15", "end": "10:10"},
    {"period": 2, "start": "10:10", "end": "11:00"},
    {"period": 3, "start": "11:15", "end": "12:10"},
    {"period": 4, "start": "12:10", "end": "13:00"},
    {"period": 5, "start": "14:00", "end": "14:30"},
    {"period": 6, "start": "14:30", "end": "15:10"},
    {"period": 7, "start": "15:10", "end": "16:00"},
    {"period": 8, "start": "16:00", "end": "16:50"},
]

def init_db():
    with app.app_context():
        db.create_all()
        if not User.query.filter_by(role='admin').first():
            db.session.add(User(reg_no='admin', name='Admin', password='admin123', role='admin'))
        if not User.query.filter_by(role='principal').first():
            db.session.add(User(reg_no='principal', name='Principal', password='principal123', role='principal'))
        db.session.commit()
        print("✅ DB ready!")

def get_current_period():
    now = datetime.now().strftime('%H:%M')
    timetable = Timetable.query.all()
    periods = timetable if timetable else [type('obj', (object,), {'period_no': p['period'], 'start_time': p['start'], 'end_time': p['end']})() for p in DEFAULT_PERIODS]
    for t in periods:
        if t.start_time <= now <= t.end_time:
            return {"period": t.period_no, "start": t.start_time, "end": t.end_time}
    return None

def get_scan_times(start_str, end_str):
    fmt = '%H:%M'
    start = datetime.strptime(start_str, fmt)
    end = datetime.strptime(end_str, fmt)
    duration = (end - start).seconds // 60
    if duration >= 50:
        gap = duration // 3
        return [0, gap, gap * 2]
    elif duration >= 30:
        return [0, duration // 2]
    else:
        return [0]

def get_student_stats(student_id):
    stats = {}
    sessions = AttendanceSession.query.filter_by(status='completed').all()
    
    if not sessions:
        teachers = User.query.filter_by(role='teacher').all()
        for teacher in teachers:
            subject = teacher.subject
            stats[subject] = {"total": 0, "attended": 0, "teacher": teacher.name, "percent": 0, "status": "safe", "safe_bunks": 0, "classes_needed": 0}
        return stats
    
    for s in sessions:
        teacher = s.teacher
        subject = teacher.subject if teacher else "Unknown"
        if subject not in stats:
            stats[subject] = {"total": 0, "attended": 0, "teacher": teacher.name if teacher else ""}
        records = AttendanceRecord.query.filter_by(session_id=s.id, student_id=student_id).all()
        stats[subject]["total"] += 1
        if records:
            present = sum(1 for r in records if r.status == 'present')
            if present >= len(records) / 2:
                stats[subject]["attended"] += 1

    for subject in stats:
        total = stats[subject]["total"]
        attended = stats[subject]["attended"]
        percent = round((attended / total * 100), 1) if total > 0 else 0
        stats[subject]["percent"] = percent
        stats[subject]["status"] = "safe" if percent >= 75 else ("warning" if percent >= 65 else "danger")
        safe_bunks = int((attended - 0.75 * total) / 0.75) if total > 0 else 0
        stats[subject]["safe_bunks"] = max(0, safe_bunks)
        if percent < 75 and total > 0:
            needed, t, a = 0, total, attended
            while (a / (t + needed + 1)) * 100 < 75:
                needed += 1; a += 1
            stats[subject]["classes_needed"] = needed
        else:
            stats[subject]["classes_needed"] = 0
    return stats

def apply_leave_and_boost(student_id, stats):
    for subject in stats:
        total = stats[subject]["total"]
        attended = stats[subject]["attended"]
        leaves = LeaveRequest.query.filter_by(student_id=student_id, status='approved').all()
        exempt_days = sum(l.days_count for l in leaves)
        total = max(1, total - exempt_days)
        percent = round((attended / total * 100), 1) if total > 0 else 0
        boosts = BoostRequest.query.filter_by(student_id=student_id, status='approved', subject=subject).all()
        boost_percent = sum(b.boost_percent for b in boosts)
        percent = min(100, percent + boost_percent)
        stats[subject]["final_percent"] = percent
        stats[subject]["exempt_days"] = exempt_days
        stats[subject]["boost_percent"] = boost_percent
        stats[subject]["status"] = "safe" if percent >= 75 else ("warning" if percent >= 65 else "danger")
    return stats

def build_report(sessions, students):
    report = []
    for student in students:
        total = len(sessions)
        attended = 0
        for s in sessions:
            records = AttendanceRecord.query.filter_by(session_id=s.id, student_id=student.id).all()
            if records:
                present = sum(1 for r in records if r.status == 'present')
                if present >= len(records) / 2:
                    attended += 1
        percent = round((attended / total * 100), 1) if total > 0 else 0
        status = 'safe' if percent >= 75 else ('warning' if percent >= 65 else 'danger')
        report.append({'student': student, 'total': total, 'attended': attended, 'percent': percent, 'status': status})
    return report

def send_hod_email(csv_content, subject_name):
    hod_email = os.getenv('HOD_EMAIL')
    sender_email = os.getenv('SENDER_EMAIL')
    sender_password = os.getenv('SENDER_PASSWORD')
    if not (hod_email and sender_email and sender_password):
        return False, "Email settings not configured!"
    try:
        msg = MIMEMultipart()
        msg['From'] = sender_email
        msg['To'] = hod_email
        msg['Subject'] = f"Attendance Report — {subject_name} — {datetime.now().strftime('%Y-%m-%d')}"
        msg.attach(MIMEText(f"Please find attached the attendance report for {subject_name}.", 'plain'))
        attachment = MIMEBase('application', 'octet-stream')
        attachment.set_payload(csv_content.encode())
        encoders.encode_base64(attachment)
        attachment.add_header('Content-Disposition', f'attachment; filename=attendance_{subject_name}.csv')
        msg.attach(attachment)
        server = smtplib.SMTP('smtp.gmail.com', 587)
        server.starttls()
        server.login(sender_email, sender_password)
        server.send_message(msg)
        server.quit()
        return True, "Email sent!"
    except Exception as e:
        return False, str(e)

def send_student_alert(student, subject, percent, level):
    sender_email = os.getenv('SENDER_EMAIL')
    sender_password = os.getenv('SENDER_PASSWORD')
    if not (sender_email and sender_password and student.gmail): return
    try:
        if level == 'danger':
            subject_line = f"🔴 DANGER: {subject} Attendance Critical!"
            body = f"Dear {student.name},\n\nYour attendance in {subject} is {percent}%.\nRequired: 75%\n\n— Bunk Prevention System"
        else:
            subject_line = f"⚠️ WARNING: {subject} Attendance Low!"
            body = f"Dear {student.name},\n\nYour attendance in {subject} is {percent}%.\nRequired: 75%\n\n— Bunk Prevention System"
        msg = MIMEMultipart()
        msg['From'] = sender_email
        msg['To'] = student.gmail
        msg['Subject'] = subject_line
        msg.attach(MIMEText(body, 'plain'))
        server = smtplib.SMTP('smtp.gmail.com', 587)
        server.starttls()
        server.login(sender_email, sender_password)
        server.send_message(msg)
        server.quit()
        print(f"✅ Alert sent to {student.name}")
    except Exception as e:
        print(f"❌ Email error: {e}")

def check_and_send_alerts(session_id):
    session_obj = AttendanceSession.query.get(session_id)
    if not session_obj: return
    teacher = session_obj.teacher
    subject = teacher.subject if teacher else "Unknown"
    students = User.query.filter_by(role='student').all()
    for student in students:
        if not student.gmail: continue
        stats = get_student_stats(student.id)
        stats = apply_leave_and_boost(student.id, stats)
        if subject not in stats: continue
        percent = stats[subject].get('final_percent', stats[subject]['percent'])
        status = stats[subject]['status']
        if status in ['danger', 'warning']:
            send_student_alert(student, subject, percent, status)

@app.route('/')
def home():
    if current_user.is_authenticated:
        return redirect(f'/{current_user.role}/dashboard')
    return redirect('/login')

@app.route('/login', methods=['GET', 'POST'])
def login():
    if request.method == 'POST':
        reg_no = request.form.get('reg_no', '').strip()
        password = request.form.get('password', '')
        role = request.form.get('role', '')
        user = User.query.filter_by(reg_no=reg_no, role=role).first()
        if user and user.password == password:
            login_user(user, remember=False)
            return redirect(f'/{role}/dashboard')
        return render_template('login.html', error="Invalid credentials!")
    return render_template('login.html')

@app.route('/logout')
@login_required
def logout():
    logout_user()
    return redirect('/login')

@app.route('/admin/dashboard')
@login_required
def admin_dashboard():
    if current_user.role != 'admin': return redirect('/')
    teachers = User.query.filter_by(role='teacher').all()
    students = User.query.filter_by(role='student').all()
    return render_template('admin/dashboard.html', teachers=teachers, students=students)

@app.route('/admin/add_teacher', methods=['GET', 'POST'])
@login_required
def add_teacher():
    if current_user.role != 'admin': return redirect('/')
    if request.method == 'POST':
        name = request.form['name'].strip()
        subject = request.form['subject'].strip()
        pwd = request.form['password']
        if User.query.filter_by(reg_no=name, role='teacher').first():
            return render_template('admin/add_teacher.html', error="Teacher already exists!")
        db.session.add(User(reg_no=name, name=name, password=pwd, role='teacher', subject=subject))
        db.session.commit()
        return redirect('/admin/dashboard')
    return render_template('admin/add_teacher.html')

@app.route('/admin/edit_teacher/<int:id>', methods=['GET', 'POST'])
@login_required
def edit_teacher(id):
    if current_user.role != 'admin': return redirect('/')
    teacher = User.query.get_or_404(id)
    if request.method == 'POST':
        teacher.name = request.form['name']
        teacher.subject = request.form['subject']
        if request.form.get('password'): teacher.password = request.form['password']
        db.session.commit()
        return redirect('/admin/dashboard')
    return render_template('admin/edit_teacher.html', teacher=teacher)

@app.route('/admin/delete_teacher/<int:id>')
@login_required
def delete_teacher(id):
    if current_user.role != 'admin': return redirect('/')
    db.session.delete(User.query.get_or_404(id))
    db.session.commit()
    return redirect('/admin/dashboard')

@app.route('/admin/add_student', methods=['GET', 'POST'])
@login_required
def add_student():
    if current_user.role != 'admin': return redirect('/')
    if request.method == 'POST':
        reg_no = request.form['reg_no'].strip()
        name = request.form['name'].strip()
        dept = request.form['dept']
        year = request.form['year']
        gmail = request.form['gmail']
        photo_data = request.form.get('photo_data')
        face_descriptor = request.form.get('face_descriptor')
        if User.query.filter_by(reg_no=reg_no).first():
            return render_template('admin/add_student.html', error="Register number already exists!")
        photo_filename = None
        if photo_data and ',' in photo_data:
            photo_filename = f"{reg_no}.jpg"
            os.makedirs(app.config['UPLOAD_FOLDER'], exist_ok=True)
            img_data = base64.b64decode(photo_data.split(',')[1])
            with open(os.path.join(app.config['UPLOAD_FOLDER'], photo_filename), 'wb') as f:
                f.write(img_data)
        db.session.add(User(reg_no=reg_no, name=name, dept=dept, year=year, gmail=gmail, password=reg_no, role='student', photo=photo_filename, face_encoding=face_descriptor))
        db.session.commit()
        return redirect('/admin/dashboard')
    return render_template('admin/add_student.html')

@app.route('/admin/edit_student/<int:id>', methods=['GET', 'POST'])
@login_required
def edit_student(id):
    if current_user.role != 'admin': return redirect('/')
    student = User.query.get_or_404(id)
    if request.method == 'POST':
        student.name = request.form['name']
        student.dept = request.form['dept']
        student.year = request.form['year']
        student.gmail = request.form['gmail']
        if request.form.get('password'): student.password = request.form['password']
        db.session.commit()
        return redirect('/admin/dashboard')
    return render_template('admin/edit_student.html', student=student)

@app.route('/admin/delete_student/<int:id>')
@login_required
def delete_student(id):
    if current_user.role != 'admin': return redirect('/')
    db.session.delete(User.query.get_or_404(id))
    db.session.commit()
    return redirect('/admin/dashboard')

@app.route('/admin/timetable', methods=['GET', 'POST'])
@login_required
def timetable():
    if current_user.role != 'admin': return redirect('/')
    teachers = User.query.filter_by(role='teacher').all()
    periods = Timetable.query.order_by(Timetable.period_no).all()
    if request.method == 'POST':
        Timetable.query.delete()
        for i in range(1, 9):
            start = request.form.get(f'start_{i}')
            end = request.form.get(f'end_{i}')
            tid = request.form.get(f'teacher_{i}')
            if start and end:
                db.session.add(Timetable(period_no=i, start_time=start, end_time=end, teacher_id=tid or None))
        db.session.commit()
        return redirect('/admin/timetable')
    return render_template('admin/timetable.html', teachers=teachers, periods=periods, defaults=DEFAULT_PERIODS)

@app.route('/admin/settings', methods=['GET', 'POST'])
@login_required
def admin_settings():
    if current_user.role != 'admin': return redirect('/')
    if request.method == 'POST':
        for key in ['hod_email', 'hod_name']:
            val = request.form.get(key, '').strip()
            s = Settings.query.filter_by(key=key).first()
            if s: s.value = val
            else: db.session.add(Settings(key=key, value=val))
        db.session.commit()
        def gv(k): s = Settings.query.filter_by(key=k).first(); return s.value if s else ''
        return render_template('admin/settings.html', success=True, hod_email=gv('hod_email'), hod_name=gv('hod_name'))
    def gv(k): s = Settings.query.filter_by(key=k).first(); return s.value if s else ''
    return render_template('admin/settings.html', success=False, hod_email=gv('hod_email'), hod_name=gv('hod_name'))

@app.route('/teacher/dashboard')
@login_required
def teacher_dashboard():
    if current_user.role != 'teacher': return redirect('/')
    period = get_current_period()
    today = datetime.now().strftime('%Y-%m-%d')
    sessions = AttendanceSession.query.filter_by(teacher_id=current_user.id, date=today).all()
    pending_leaves = LeaveRequest.query.filter_by(teacher_id=current_user.id, status='pending').count()
    return render_template('teacher/dashboard.html', period=period, sessions=sessions, today=today, pending_leaves=pending_leaves)

@app.route('/teacher/start_attendance', methods=['POST'])
@login_required
def start_attendance():
    if current_user.role != 'teacher': return jsonify({'error': 'Unauthorized'}), 403
    period = get_current_period()
    if not period:
        period = {"period": 1, "start": "09:00", "end": "17:00"}
    today = datetime.now().strftime('%Y-%m-%d')
    existing = AttendanceSession.query.filter_by(teacher_id=current_user.id, period_no=period['period'], date=today).first()
    if existing:
        return jsonify({'error': 'Attendance already taken for this period!', 'session_id': existing.id}), 400
    s = AttendanceSession(teacher_id=current_user.id, period_no=period['period'], date=today, status='active')
    db.session.add(s); db.session.commit()
    intervals = get_scan_times(period['start'], period['end'])
    return jsonify({'session_id': s.id, 'period': period['period'], 'start': period['start'], 'end': period['end'], 'scan_count': len(intervals), 'scan_intervals': intervals})

@app.route('/teacher/get_active_session')
@login_required
def get_active_session():
    today = datetime.now().strftime('%Y-%m-%d')
    period = get_current_period()
    if not period: return jsonify({'session_id': None})
    existing = AttendanceSession.query.filter_by(teacher_id=current_user.id, period_no=period['period'], date=today).first()
    if existing: return jsonify({'session_id': existing.id})
    return jsonify({'session_id': None})

@app.route('/teacher/get_descriptors')
@login_required
def get_descriptors():
    students = User.query.filter_by(role='student').all()
    result = []
    for s in students:
        if s.face_encoding:
            try:
                descriptors = json.loads(s.face_encoding)
                if isinstance(descriptors[0], list):
                    result.append({'name': s.name, 'id': s.id, 'descriptors': descriptors})
                else:
                    result.append({'name': s.name, 'id': s.id, 'descriptors': [descriptors]})
            except: pass
    return jsonify({'students': result})

@app.route('/teacher/process_scan_faceapi', methods=['POST'])
@login_required
def process_scan_faceapi():
    if current_user.role != 'teacher': return jsonify({'error': 'Unauthorized'}), 403
    data = request.get_json()
    session_id = data.get('session_id')
    scan_no = data.get('scan_no')
    present_ids = data.get('present_ids', [])
    students = User.query.filter_by(role='student').all()
    for student in students:
        db.session.add(AttendanceRecord(session_id=session_id, student_id=student.id, scan_no=scan_no, status='present' if student.id in present_ids else 'absent'))
    db.session.commit()
    return jsonify({'success': True, 'present': len(present_ids), 'total': len(students)})

@app.route('/teacher/complete_session', methods=['POST'])
@login_required
def complete_session():
    data = request.get_json()
    s = AttendanceSession.query.get(data.get('session_id'))
    if s:
        s.status = 'completed'
        db.session.commit()
        check_and_send_alerts(s.id)
    return jsonify({'success': True})

@app.route('/teacher/reports')
@login_required
def teacher_reports():
    if current_user.role != 'teacher': return redirect('/')
    filter_type = request.args.get('filter', 'today')
    att_filter = request.args.get('att', 'all')
    today = datetime.now().strftime('%Y-%m-%d')
    if filter_type == 'today':
        sessions = AttendanceSession.query.filter_by(teacher_id=current_user.id, date=today, status='completed').all()
    elif filter_type == 'week':
        week_ago = (datetime.now() - timedelta(days=7)).strftime('%Y-%m-%d')
        sessions = AttendanceSession.query.filter(AttendanceSession.teacher_id == current_user.id, AttendanceSession.date >= week_ago, AttendanceSession.status == 'completed').all()
    else:
        sessions = AttendanceSession.query.filter_by(teacher_id=current_user.id, status='completed').all()
    students = User.query.filter_by(role='student').all()
    report = build_report(sessions, students)
    if att_filter == 'low': report = [r for r in report if r['percent'] < 75]
    elif att_filter == 'danger': report = [r for r in report if r['percent'] < 65]
    return render_template('teacher/reports.html', report=report, filter_type=filter_type, att_filter=att_filter)

@app.route('/teacher/export_csv')
@login_required
def export_csv():
    if current_user.role != 'teacher': return redirect('/')
    filter_type = request.args.get('filter', 'all')
    att_filter = request.args.get('att', 'all')
    today = datetime.now().strftime('%Y-%m-%d')
    if filter_type == 'today':
        sessions = AttendanceSession.query.filter_by(teacher_id=current_user.id, date=today, status='completed').all()
    elif filter_type == 'week':
        week_ago = (datetime.now() - timedelta(days=7)).strftime('%Y-%m-%d')
        sessions = AttendanceSession.query.filter(AttendanceSession.teacher_id == current_user.id, AttendanceSession.date >= week_ago, AttendanceSession.status == 'completed').all()
    else:
        sessions = AttendanceSession.query.filter_by(teacher_id=current_user.id, status='completed').all()
    students = User.query.filter_by(role='student').all()
    report = build_report(sessions, students)
    if att_filter == 'low': report = [r for r in report if r['percent'] < 75]
    elif att_filter == 'danger': report = [r for r in report if r['percent'] < 65]
    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow(['Reg No', 'Name', 'Dept', 'Year', 'Subject', 'Total', 'Attended', 'Percentage', 'Status'])
    for r in report:
        writer.writerow([r['student'].reg_no, r['student'].name, r['student'].dept, r['student'].year, current_user.subject, r['total'], r['attended'], f"{r['percent']}%", r['status'].capitalize()])
    csv_content = output.getvalue()
    send_hod_email(csv_content, current_user.subject)
    return Response(csv_content, mimetype='text/csv', headers={"Content-Disposition": f"attachment;filename=attendance_{current_user.subject}_{today}.csv"})

@app.route('/teacher/leave_requests')
@login_required
def teacher_leave_requests():
    if current_user.role != 'teacher': return redirect('/')
    pending = LeaveRequest.query.filter_by(teacher_id=current_user.id, status='pending').all()
    approved = LeaveRequest.query.filter_by(teacher_id=current_user.id, status='approved').all()
    students = User.query.filter_by(role='student').all()
    return render_template('teacher/leave_requests.html', pending=pending, approved=approved, students=students)

@app.route('/teacher/leave/approve/<int:id>')
@login_required
def approve_leave(id):
    if current_user.role != 'teacher': return redirect('/')
    leave = LeaveRequest.query.get_or_404(id)
    leave.status = 'approved'
    db.session.commit()
    return redirect('/teacher/leave_requests')

@app.route('/teacher/leave/reject/<int:id>')
@login_required
def reject_leave(id):
    if current_user.role != 'teacher': return redirect('/')
    leave = LeaveRequest.query.get_or_404(id)
    leave.status = 'rejected'
    db.session.commit()
    return redirect('/teacher/leave_requests')

@app.route('/teacher/boost_request', methods=['GET', 'POST'])
@login_required
def teacher_boost_request():
    if current_user.role != 'teacher': return redirect('/')
    students = User.query.filter_by(role='student').all()
    sent_requests = BoostRequest.query.filter_by(teacher_id=current_user.id).order_by(BoostRequest.created_at.desc()).all()
    for r in sent_requests:
        stats = get_student_stats(r.student_id)
        r.current_percent = stats.get(r.subject, {}).get('percent', 0)
    if request.method == 'POST':
        boost = BoostRequest(teacher_id=current_user.id, student_id=request.form['student_id'], subject=current_user.subject, reason=request.form['reason'])
        db.session.add(boost)
        db.session.commit()
        sent_requests = BoostRequest.query.filter_by(teacher_id=current_user.id).order_by(BoostRequest.created_at.desc()).all()
        for r in sent_requests:
            stats = get_student_stats(r.student_id)
            r.current_percent = stats.get(r.subject, {}).get('percent', 0)
        return render_template('teacher/boost_request.html', students=students, sent_requests=sent_requests, success=True)
    return render_template('teacher/boost_request.html', students=students, sent_requests=sent_requests)

@app.route('/student/dashboard')
@login_required
def student_dashboard():
    if current_user.role != 'student': return redirect('/')
    stats = get_student_stats(current_user.id)
    stats = apply_leave_and_boost(current_user.id, stats)
    return render_template('student/dashboard.html', stats=stats)

@app.route('/student/leave', methods=['GET', 'POST'])
@login_required
def student_leave():
    if current_user.role != 'student': return redirect('/')
    teachers = User.query.filter_by(role='teacher').all()
    requests_list = LeaveRequest.query.filter_by(student_id=current_user.id).order_by(LeaveRequest.created_at.desc()).all()
    if request.method == 'POST':
        today = date.today()
        first_day = today.replace(day=1)
        if today.month == 12:
            next_month = today.replace(year=today.year + 1, month=1, day=1)
        else:
            next_month = today.replace(month=today.month + 1, day=1)
        request_count = LeaveRequest.query.filter(LeaveRequest.student_id == current_user.id, LeaveRequest.created_at >= first_day, LeaveRequest.created_at < next_month).count()
        if request_count >= 3:
            return render_template('student/leave.html', teachers=teachers, requests=requests_list, error="❌ Max 3 leave requests per month!")
        leave_type = request.form['leave_type']
        receiver_type = request.form['receiver_type']
        from_date = request.form['from_date']
        to_date = request.form['to_date']
        reason = request.form['reason']
        if receiver_type == 'principal':
            teacher_id = None
        else:
            teacher_id = request.form.get('teacher_id')
        fd = date.fromisoformat(from_date)
        td = date.fromisoformat(to_date)
        days = (td - fd).days + 1
        doc_filename = None
        if 'document' in request.files:
            file = request.files['document']
            if file and file.filename:
                doc_filename = f"leave_{current_user.reg_no}_{from_date}.{file.filename.rsplit('.',1)[-1]}"
                os.makedirs('static/uploads', exist_ok=True)
                file.save(os.path.join('static/uploads', doc_filename))
        leave = LeaveRequest(student_id=current_user.id, teacher_id=teacher_id, leave_type=leave_type, from_date=from_date, to_date=to_date, reason=reason, document=doc_filename, days_count=days)
        db.session.add(leave)
        db.session.commit()
        return render_template('student/leave.html', teachers=teachers, requests=requests_list, success=True)
    return render_template('student/leave.html', teachers=teachers, requests=requests_list)

@app.route('/student/change_password', methods=['GET', 'POST'])
@login_required
def change_password():
    if current_user.role != 'student': return redirect('/')
    if request.method == 'POST':
        if current_user.password == request.form['old_password']:
            current_user.password = request.form['new_password']
            db.session.commit()
            return redirect('/student/dashboard')
        return render_template('student/change_password.html', error="Wrong current password!")
    return render_template('student/change_password.html')

@app.route('/principal/dashboard')
@login_required
def principal_dashboard():
    if current_user.role != 'principal': return redirect('/')
    students = User.query.filter_by(role='student').all()
    teachers = User.query.filter_by(role='teacher').all()
    low_attendance = []
    safe_count = 0
    warning_count = 0
    danger_count = 0
    subject_totals = {}
    for student in students:
        stats = get_student_stats(student.id)
        stats = apply_leave_and_boost(student.id, stats)
        for subject, data in stats.items():
            final_percent = data.get('final_percent', data['percent'])
            if final_percent < 75:
                low_attendance.append({'student': student, 'subject': subject, 'percent': final_percent, 'status': data['status']})
            if data['status'] == 'safe': safe_count += 1
            elif data['status'] == 'warning': warning_count += 1
            else: danger_count += 1
            if subject not in subject_totals:
                subject_totals[subject] = {'total': 0, 'count': 0}
            subject_totals[subject]['total'] += final_percent
            subject_totals[subject]['count'] += 1
    subject_data = [{'subject': subj, 'avg': round(vals['total'] / vals['count'], 1) if vals['count'] > 0 else 0} for subj, vals in subject_totals.items()]
    today = datetime.now().strftime('%Y-%m-%d')
    teacher_sessions = {}
    for t in teachers:
        count = AttendanceSession.query.filter_by(teacher_id=t.id, date=today, status='completed').count()
        teacher_sessions[t.id] = count
    pending_boosts = BoostRequest.query.filter_by(status='pending').count()
    return render_template('principal/dashboard.html', students=students, teachers=teachers, low_attendance=low_attendance, safe_count=safe_count, warning_count=warning_count, danger_count=danger_count, subject_data=subject_data, teacher_sessions=teacher_sessions, pending_boosts=pending_boosts)

@app.route('/principal/boost_requests')
@login_required
def principal_boost_requests():
    if current_user.role != 'principal': return redirect('/')
    pending = BoostRequest.query.filter_by(status='pending').all()
    approved = BoostRequest.query.filter_by(status='approved').all()
    for r in pending:
        stats = get_student_stats(r.student_id)
        r.current_percent = stats.get(r.subject, {}).get('percent', 0)
    return render_template('principal/boost_requests.html', pending=pending, approved=approved)

@app.route('/principal/boost/approve/<int:id>', methods=['POST'])
@login_required
def approve_boost(id):
    if current_user.role != 'principal': return redirect('/')
    boost = BoostRequest.query.get_or_404(id)
    boost.boost_percent = float(request.form.get('boost_percent', 0))
    boost.status = 'approved'
    db.session.commit()
    return redirect('/principal/boost_requests')

@app.route('/principal/boost/reject/<int:id>')
@login_required
def reject_boost(id):
    if current_user.role != 'principal': return redirect('/')
    boost = BoostRequest.query.get_or_404(id)
    boost.status = 'rejected'
    db.session.commit()
    return redirect('/principal/boost_requests')

@app.route('/uploads/<filename>')
@login_required
def uploaded_file(filename):
    return send_from_directory('static/uploads', filename)

@app.route('/api/save_encoding', methods=['POST'])
@login_required
def save_encoding():
    data = request.get_json()
    student = User.query.get(data.get('student_id'))
    if student:
        student.face_encoding = json.dumps(data.get('encoding'))
        db.session.commit()
        return jsonify({'success': True})
    return jsonify({'error': 'Not found'}), 404

if __name__ == '__main__':
    init_db()
    app.run(debug=True)