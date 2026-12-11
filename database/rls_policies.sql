-- Run only in Supabase SQL Editor after schema.sql and indexes.sql.
-- This script links profiles to Supabase Auth and protects candidate/HR data.

ALTER TABLE profiles ENABLE ROW LEVEL SECURITY;
ALTER TABLE user_roles ENABLE ROW LEVEL SECURITY;
ALTER TABLE candidate_profiles ENABLE ROW LEVEL SECURITY;
ALTER TABLE job_vacancies ENABLE ROW LEVEL SECURITY;
ALTER TABLE job_requirements ENABLE ROW LEVEL SECURITY;
ALTER TABLE job_applications ENABLE ROW LEVEL SECURITY;
ALTER TABLE candidate_documents ENABLE ROW LEVEL SECURITY;
ALTER TABLE ai_assessments ENABLE ROW LEVEL SECURITY;
ALTER TABLE candidate_rankings ENABLE ROW LEVEL SECURITY;
ALTER TABLE interviews ENABLE ROW LEVEL SECURITY;
ALTER TABLE interview_feedback ENABLE ROW LEVEL SECURITY;
ALTER TABLE application_status_history ENABLE ROW LEVEL SECURITY;
ALTER TABLE notifications ENABLE ROW LEVEL SECURITY;
ALTER TABLE selection_decisions ENABLE ROW LEVEL SECURITY;
ALTER TABLE recruitment_reports ENABLE ROW LEVEL SECURITY;
ALTER TABLE audit_logs ENABLE ROW LEVEL SECURITY;

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conname = 'profiles_auth_user_id_fkey'
    ) THEN
        ALTER TABLE profiles
            ADD CONSTRAINT profiles_auth_user_id_fkey
            FOREIGN KEY (auth_user_id) REFERENCES auth.users(id) ON DELETE CASCADE;
    END IF;
END $$;

CREATE OR REPLACE FUNCTION is_hr()
RETURNS BOOLEAN LANGUAGE sql STABLE SECURITY DEFINER SET search_path = public AS $$
    SELECT EXISTS (
        SELECT 1
        FROM public.user_roles ur
        JOIN public.profiles p ON p.id = ur.profile_id
        WHERE p.auth_user_id = auth.uid() AND ur.role = 'hr'
    );
$$;

CREATE OR REPLACE FUNCTION current_profile_id()
RETURNS UUID LANGUAGE sql STABLE SECURITY DEFINER SET search_path = public AS $$
    SELECT id FROM public.profiles WHERE auth_user_id = auth.uid() LIMIT 1;
$$;

-- Profiles
CREATE POLICY "Candidates read own profile" ON profiles FOR SELECT
USING (auth_user_id = auth.uid() OR is_hr());
CREATE POLICY "Users update own profile" ON profiles FOR UPDATE
USING (auth_user_id = auth.uid()) WITH CHECK (auth_user_id = auth.uid());
CREATE POLICY "Authenticated users insert own profile" ON profiles FOR INSERT
WITH CHECK (auth_user_id = auth.uid());

-- Roles are protected from ordinary writes.
CREATE POLICY "Read own role" ON user_roles FOR SELECT
USING (profile_id = current_profile_id() OR is_hr());

-- Candidate profiles and documents
CREATE POLICY "Own candidate profile" ON candidate_profiles FOR ALL
USING (profile_id = current_profile_id() OR is_hr())
WITH CHECK (profile_id = current_profile_id() OR is_hr());

CREATE POLICY "Own candidate documents" ON candidate_documents FOR ALL
USING (
    candidate_profile_id IN (
        SELECT cp.id FROM candidate_profiles cp WHERE cp.profile_id = current_profile_id()
    ) OR is_hr()
)
WITH CHECK (
    candidate_profile_id IN (
        SELECT cp.id FROM candidate_profiles cp WHERE cp.profile_id = current_profile_id()
    ) OR is_hr()
);

-- Published vacancies are public; only HR can change vacancies.
CREATE POLICY "Published vacancies are public" ON job_vacancies FOR SELECT
USING (status = 'published' OR created_by = current_profile_id() OR is_hr());
CREATE POLICY "HR manage vacancies" ON job_vacancies FOR ALL
USING (is_hr()) WITH CHECK (is_hr());
CREATE POLICY "Published requirements are public" ON job_requirements FOR SELECT
USING (
    EXISTS (
        SELECT 1 FROM job_vacancies j
        WHERE j.id = job_vacancy_id AND (j.status = 'published' OR j.created_by = current_profile_id())
    ) OR is_hr()
);
CREATE POLICY "HR manage requirements" ON job_requirements FOR ALL
USING (is_hr()) WITH CHECK (is_hr());

-- Applications, assessments and rankings
CREATE POLICY "Own applications or HR" ON job_applications FOR SELECT
USING (
    candidate_profile_id IN (
        SELECT cp.id FROM candidate_profiles cp WHERE cp.profile_id = current_profile_id()
    ) OR is_hr()
);
CREATE POLICY "Candidates create own applications" ON job_applications FOR INSERT
WITH CHECK (
    candidate_profile_id IN (
        SELECT cp.id FROM candidate_profiles cp WHERE cp.profile_id = current_profile_id()
    )
);
CREATE POLICY "HR update applications" ON job_applications FOR UPDATE
USING (is_hr()) WITH CHECK (is_hr());

CREATE POLICY "Own assessments or HR" ON ai_assessments FOR SELECT
USING (
    application_id IN (
        SELECT ja.id FROM job_applications ja
        JOIN candidate_profiles cp ON cp.id = ja.candidate_profile_id
        WHERE cp.profile_id = current_profile_id()
    ) OR is_hr()
);
CREATE POLICY "HR manage assessments" ON ai_assessments FOR ALL
USING (is_hr()) WITH CHECK (is_hr());

CREATE POLICY "HR manage rankings" ON candidate_rankings FOR ALL
USING (is_hr()) WITH CHECK (is_hr());

-- Interviews and decisions
CREATE POLICY "Own interviews or HR" ON interviews FOR SELECT
USING (
    application_id IN (
        SELECT ja.id FROM job_applications ja
        JOIN candidate_profiles cp ON cp.id = ja.candidate_profile_id
        WHERE cp.profile_id = current_profile_id()
    ) OR is_hr()
);
CREATE POLICY "HR manage interviews" ON interviews FOR ALL
USING (is_hr()) WITH CHECK (is_hr());

CREATE POLICY "HR feedback" ON interview_feedback FOR ALL
USING (is_hr()) WITH CHECK (is_hr());
CREATE POLICY "Own status history or HR" ON application_status_history FOR SELECT
USING (
    application_id IN (
        SELECT ja.id FROM job_applications ja
        JOIN candidate_profiles cp ON cp.id = ja.candidate_profile_id
        WHERE cp.profile_id = current_profile_id()
    ) OR is_hr()
);
CREATE POLICY "HR write status history" ON application_status_history FOR INSERT
WITH CHECK (is_hr());

CREATE POLICY "Own notifications" ON notifications FOR SELECT
USING (recipient_profile_id = current_profile_id() OR is_hr());
CREATE POLICY "Update own notifications" ON notifications FOR UPDATE
USING (recipient_profile_id = current_profile_id()) WITH CHECK (recipient_profile_id = current_profile_id());
CREATE POLICY "HR create notifications" ON notifications FOR INSERT
WITH CHECK (is_hr());

CREATE POLICY "Own decision or HR" ON selection_decisions FOR SELECT
USING (
    application_id IN (
        SELECT ja.id FROM job_applications ja
        JOIN candidate_profiles cp ON cp.id = ja.candidate_profile_id
        WHERE cp.profile_id = current_profile_id()
    ) OR is_hr()
);
CREATE POLICY "HR manage decisions" ON selection_decisions FOR ALL
USING (is_hr()) WITH CHECK (is_hr());

CREATE POLICY "HR reports" ON recruitment_reports FOR ALL
USING (is_hr()) WITH CHECK (is_hr());
CREATE POLICY "HR audit logs" ON audit_logs FOR SELECT
USING (is_hr());

-- Private CV bucket. Supabase Storage policies are path-based.
INSERT INTO storage.buckets (id, name, public)
VALUES ('candidate-cvs', 'candidate-cvs', false)
ON CONFLICT (id) DO UPDATE SET public = false;

CREATE POLICY "Candidate upload own CV" ON storage.objects FOR INSERT
WITH CHECK (
    bucket_id = 'candidate-cvs'
    AND (storage.foldername(name))[1] = replace(auth.uid()::text, '-', '')
);
CREATE POLICY "Candidate read own CV" ON storage.objects FOR SELECT
USING (
    bucket_id = 'candidate-cvs'
    AND (
        (storage.foldername(name))[1] = replace(auth.uid()::text, '-', '')
        OR is_hr()
    )
);
CREATE POLICY "HR delete CV" ON storage.objects FOR DELETE
USING (bucket_id = 'candidate-cvs' AND is_hr());
