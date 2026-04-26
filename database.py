from flask_sqlalchemy import SQLAlchemy
from flask_login import UserMixin
from datetime import datetime

db = SQLAlchemy()

# ─── USERS ───
class User(UserMixin, db.Model):
    __tablename__ = 'users'
    id            = db.Column(db.Integer, primary_key=True)
    reg_no        = db.Column(db.String(50), unique=True, nullable=False)
    name          = db.Column(db.String(100), nullable=False)
    password      = db.Column(db.String(200), nullable=False)
    role          = db.Column(db.String(20), nullable=False)
    dept          = db.Column(db.String(50))
    year          = db.Column(db.String(10))
    gmail         = db.Column(db.String(100))
    subject       = db.Column(db.String(100))
    photo         = db.Column(db.String(200))
    face_encoding = db.Column(db.Text)
    created_at    = db.Column(db.DateTime, default=datetime.now)

# ─── TIMETABLE ───
class Timetable(db.Model):
    __tablename__ = 'timetable'
    id         = db.Column(db.Integer, primary_key=True)
    period_no  = db.Column(db.Integer, nullable=False)
    start_time = db.Column(db.String(10), nullable=False)
    end_time   = db.Column(db.String(10), nullable=False)
    teacher_id = db.Column(db.Integer, db.ForeignKey('users.id'))
    teacher    = db.relationship('User', foreign_keys=[teacher_id])

# ─── ATTENDANCE SESSION ───
class AttendanceSession(db.Model):
    __tablename__ = 'attendance_session'
    id         = db.Column(db.Integer, primary_key=True)
    teacher_id = db.Column(db.Integer, db.ForeignKey('users.id'))
    period_no  = db.Column(db.Integer)
    date       = db.Column(db.String(20), default=lambda: datetime.now().strftime('%Y-%m-%d'))
    started_at = db.Column(db.DateTime, default=datetime.now)
    status     = db.Column(db.String(20), default='active')
    teacher    = db.relationship('User', foreign_keys=[teacher_id])

# ─── ATTENDANCE RECORD ───
class AttendanceRecord(db.Model):
    __tablename__ = 'attendance_record'
    id         = db.Column(db.Integer, primary_key=True)
    session_id = db.Column(db.Integer, db.ForeignKey('attendance_session.id'))
    student_id = db.Column(db.Integer, db.ForeignKey('users.id'))
    scan_no    = db.Column(db.Integer)
    status     = db.Column(db.String(20))
    timestamp  = db.Column(db.DateTime, default=datetime.now)
    session    = db.relationship('AttendanceSession', foreign_keys=[session_id])
    student    = db.relationship('User', foreign_keys=[student_id])

# ─── SETTINGS ───
class Settings(db.Model):
    __tablename__ = 'settings'
    id    = db.Column(db.Integer, primary_key=True)
    key   = db.Column(db.String(50), unique=True)
    value = db.Column(db.String(200))

# ─── LEAVE REQUEST (Student → Teacher) ───
class LeaveRequest(db.Model):
    __tablename__ = 'leave_request'
    id         = db.Column(db.Integer, primary_key=True)
    student_id = db.Column(db.Integer, db.ForeignKey('users.id'))
    teacher_id = db.Column(db.Integer, db.ForeignKey('users.id'))
    leave_type = db.Column(db.String(50))   # Medical, OD, Leave Letter, Sports, Event
    from_date  = db.Column(db.String(20))
    to_date    = db.Column(db.String(20))
    reason     = db.Column(db.Text)
    document   = db.Column(db.String(200))  # uploaded filename
    status     = db.Column(db.String(20), default='pending')  # pending, approved, rejected
    days_count = db.Column(db.Integer, default=0)  # calculated days
    created_at = db.Column(db.DateTime, default=datetime.now)
    student    = db.relationship('User', foreign_keys=[student_id])
    teacher    = db.relationship('User', foreign_keys=[teacher_id])

# ─── BOOST REQUEST (Teacher → Principal) ───
class BoostRequest(db.Model):
    __tablename__ = 'boost_request'
    id            = db.Column(db.Integer, primary_key=True)
    teacher_id    = db.Column(db.Integer, db.ForeignKey('users.id'))
    student_id    = db.Column(db.Integer, db.ForeignKey('users.id'))
    subject       = db.Column(db.String(100))
    reason        = db.Column(db.Text)
    boost_percent = db.Column(db.Float, default=0)   # principal sets this
    status        = db.Column(db.String(20), default='pending')  # pending, approved, rejected
    created_at    = db.Column(db.DateTime, default=datetime.now)
    teacher       = db.relationship('User', foreign_keys=[teacher_id])
    student       = db.relationship('User', foreign_keys=[student_id])
    recommendation = db.Column(db.Text)   # ✅ NEW