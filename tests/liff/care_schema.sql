-- 端對端測試用的最小業務資料表與合成資料。只在 test_care_db.py 建立的可丟棄資料庫使用。
CREATE TABLE roles(id int primary key, code text, name_zh_tw text, is_active boolean default true);
CREATE TABLE languages(id int primary key, code text, is_active boolean default true);
CREATE TABLE app_users(id uuid primary key default gen_random_uuid(), line_user_id text unique, display_name text,
  role_id int references roles, language_id int, is_active boolean default true, current_rich_menu_id text,
  picture_url text, created_at timestamptz default now(), updated_at timestamptz default now(), last_seen_at timestamptz);
CREATE TABLE rich_menus(id serial primary key, role_id int, menu_key text, line_rich_menu_id text, is_active boolean, updated_at timestamptz);
CREATE TABLE user_rich_menu_bindings(id serial primary key);
CREATE TABLE operation_logs(id serial primary key);
CREATE TABLE patients(id uuid primary key default gen_random_uuid(), linked_user_id uuid references app_users,
  full_name text, notes text, is_active boolean default true, created_at timestamptz default now(), updated_at timestamptz default now());
CREATE TABLE families(id uuid primary key default gen_random_uuid(), family_name text, created_by uuid, is_active boolean default true);
CREATE TABLE family_members(family_id uuid, user_id uuid, member_role text, is_active boolean default true, is_admin boolean default false,
  added_by uuid, removed_at timestamptz, created_at timestamptz default now(), updated_at timestamptz, unique(family_id,user_id));
CREATE TABLE family_line_groups(family_id uuid, line_group_id text unique, bound_by uuid, is_active boolean default true, updated_at timestamptz);
CREATE TABLE caregiver_patient_assignments(caregiver_user_id uuid, elder_user_id uuid, is_active boolean default true, created_at timestamptz default now(),
  family_id uuid, assigned_by uuid, ended_at timestamptz, updated_at timestamptz, unique(family_id,caregiver_user_id,elder_user_id));
CREATE TABLE emergency_contacts(patient_id uuid, contact_name text, relationship text, phone_number text, line_user_id text,
  priority_order int, is_active boolean default true, created_at timestamptz default now(), updated_at timestamptz, unique(patient_id,priority_order));
CREATE TABLE medications(id uuid primary key default gen_random_uuid(), patient_id uuid, medication_name text, generic_name text,
  dosage text, dosage_form text, instructions text, start_date date, end_date date, is_active boolean default true, dispense_date date,
  course_days int, total_quantity numeric, dose_per_time numeric, times_per_day numeric, quantity_unit text,
  created_at timestamptz default now(), updated_at timestamptz);
CREATE TABLE medication_schedules(id uuid primary key default gen_random_uuid(), medication_id uuid, schedule_time time, dose_amount text,
  before_or_after_meal text, meal_slot text, is_active boolean default true, starts_on date, ends_on date,
  weekdays int[] default '{1,2,3,4,5,6,7}');
CREATE TYPE log_status AS ENUM ('scheduled','taken','missed');
CREATE TABLE medication_logs(id uuid primary key default gen_random_uuid(), schedule_id uuid, medication_id uuid, patient_id uuid,
  scheduled_at timestamptz, taken_at timestamptz, status log_status, reported_by uuid, note text, created_at timestamptz, updated_at timestamptz,
  scheduled_local_date date generated always as ((scheduled_at at time zone 'Asia/Taipei')::date) stored);
CREATE TABLE medication_inventory_adjustments(medication_id uuid, patient_id uuid, adjusted_by uuid, calculated_quantity numeric,
  actual_quantity numeric, quantity_difference numeric, reason text, created_at timestamptz default now());
CREATE TABLE calendar_events(id uuid primary key default gen_random_uuid(), patient_id uuid, title text, description text, location text,
  starts_at timestamptz, ends_at timestamptz, all_day boolean, event_type text, created_by uuid, source_type text,
  is_active boolean default true, updated_at timestamptz);
CREATE TABLE abnormal_reports(id serial primary key, patient_id uuid, reported_by uuid, report_type text, severity text,
  description text, occurred_at timestamptz, is_active boolean, created_at timestamptz default now());
CREATE TABLE user_operation_states(user_id uuid primary key, action text, step text, payload jsonb, updated_at timestamptz);
CREATE TABLE ai_medication_scans(id uuid primary key default gen_random_uuid(), patient_id uuid, uploaded_by uuid, line_message_id text,
  image_path text, processing_status text, original_text text, parsed_result jsonb, created_at timestamptz);
INSERT INTO roles VALUES(1,'elderly','長者'),(2,'family','家屬'),(3,'caregiver','看護');
INSERT INTO languages VALUES(1,'zh-TW'),(2,'en'),(3,'id');
INSERT INTO app_users(line_user_id,display_name,role_id,language_id) VALUES
  ('U-elder','王秀英',1,1),('U-elder2','林阿月',1,1),('U-daughter','陳美玲',2,1),('U-son','陳志明',2,1),
  ('U-care','Siti',3,3),('U-other','Other caregiver',3,2),('U-stranger','外人',2,1);
INSERT INTO patients(linked_user_id,full_name) SELECT id,display_name FROM app_users WHERE role_id=1;
INSERT INTO families DEFAULT VALUES;
INSERT INTO family_members(family_id,user_id,member_role,is_active,is_admin)
  SELECT f.id,u.id,CASE WHEN u.role_id=1 THEN 'elderly' ELSE 'family' END,TRUE,u.line_user_id='U-daughter'
  FROM families f, app_users u WHERE u.line_user_id IN ('U-elder','U-daughter','U-son');
INSERT INTO family_line_groups(family_id,line_group_id) SELECT id,'C-group' FROM families;
INSERT INTO caregiver_patient_assignments(caregiver_user_id,elder_user_id)
  SELECT c.id,e.id FROM app_users c, app_users e WHERE c.line_user_id='U-care' AND e.line_user_id IN ('U-elder','U-elder2');
INSERT INTO emergency_contacts(patient_id,contact_name,relationship,phone_number,line_user_id,priority_order)
  SELECT p.id,x.* FROM patients p,(VALUES ('陳美玲','女兒','0912-345-678','U-daughter',1),('測試短號','其他','119',NULL,2)) x WHERE p.full_name='王秀英';
INSERT INTO medications(patient_id,medication_name,generic_name,dosage,instructions,start_date,total_quantity,dose_per_time,times_per_day,quantity_unit)
  SELECT p.id,x.n,x.g,x.d,'每日',current_date-10,60,1,2,'顆' FROM patients p,(VALUES ('脈優錠','Amlodipine','5 mg'),('庫魯化錠','Metformin','500 mg')) x(n,g,d) WHERE p.full_name='王秀英';
INSERT INTO medication_schedules(medication_id,schedule_time,dose_amount,meal_slot,before_or_after_meal)
  SELECT id,t.at,'1 顆',t.slot,'飯後' FROM medications,(VALUES (time '08:00','breakfast'),(time '12:30','lunch'),(time '18:00','dinner')) t(at,slot)
  WHERE medication_name='庫魯化錠' OR t.slot='lunch';
