from fastapi import FastAPI, Depends, HTTPException
from sqlalchemy.orm import Session
from argon2 import PasswordHasher

from .database import Base, engine, SessionLocal
from .models import Parent, Child, Device, Event
from .schemas import ParentCreate, ChildCreate, EventCreate

app = FastAPI(
    title="OGK Server",
    version="0.1.0"
)

Base.metadata.create_all(bind=engine)

password_hasher = PasswordHasher()


# Lấy database session cho mỗi request
def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


@app.get("/health")
def health():
    return {"status": "healthy"}


# Tạo Parent
@app.post("/parents", status_code=201)
def create_parent(
    request: ParentCreate,
    db: Session = Depends(get_db)
):
    existing = db.query(Parent).filter(
        Parent.username == request.username
    ).first()

    if existing:
        raise HTTPException(
            status_code=409,
            detail="Username already exists"
        )

    parent = Parent(
        username=request.username,
        password_hash=password_hasher.hash(request.password)
    )

    db.add(parent)
    db.commit()
    db.refresh(parent)

    return {
        "id": parent.id,
        "username": parent.username
    }


# Tạo Child
@app.post("/parents/{parent_id}/children", status_code=201)
def create_child(
    parent_id: int,
    request: ChildCreate,
    db: Session = Depends(get_db)
):
    parent = db.query(Parent).filter(
        Parent.id == parent_id
    ).first()

    if parent is None:
        raise HTTPException(
            status_code=404,
            detail="Parent not found"
        )

    child = Child(
        parent_id=parent_id,
        display_name=request.display_name
    )

    db.add(child)
    db.commit()
    db.refresh(child)

    return {
        "id": child.id,
        "parent_id": child.parent_id,
        "display_name": child.display_name
    }


# Agent gửi Event
@app.post("/events", status_code=201)
def create_event(
    request: EventCreate,
    db: Session = Depends(get_db)
):
    device = db.query(__import__(
        "models"
    ).Device).filter(
        __import__("models").Device.id == request.device_id
    ).first()

    child = db.query(Child).filter(
        Child.id == request.child_id
    ).first()

    if device is None or child is None:
        raise HTTPException(
            status_code=404,
            detail="Device or Child not found"
        )

    event = Event(**request.model_dump())

    db.add(event)
    db.commit()
    db.refresh(event)

    return {
        "message": "Event received",
        "event_id": event.id
    }